"""Server-side LLM show-notes generator for MinusPod episodes."""
import html as html_lib
import logging
import re

from utils.prompt import strip_html

logger = logging.getLogger(__name__)

# Threshold below which publisher show notes are treated as empty/thin in 'auto' mode.
MIN_SUBSTANTIVE_SHOW_NOTES_CHARS = 160

# Single-pass transcript budget; longer transcripts use map-reduce chunking so
# 2-3 hour episodes are never truncated.
SINGLE_PASS_TRANSCRIPT_CHARS = 28_000
CHUNK_TRANSCRIPT_CHARS = 24_000
MAX_DESCRIPTION_CHARS = 4_000
MAX_SHOW_NOTES_TOKENS = 2_048
MAX_CHUNK_SUMMARY_TOKENS = 768

_URL_RE = re.compile(r'https?://\S+|www\.\S+', re.IGNORECASE)
_FENCE_START_RE = re.compile(r'^```[a-zA-Z]*\s*')
_FENCE_END_RE = re.compile(r'\s*```$')
_HTML_COMMENT_RE = re.compile(r'<!--.*?-->', re.DOTALL)
_DANGEROUS_BLOCK_RE = re.compile(
    r'<(script|style|iframe|object|embed|svg|math|noscript|template|form|textarea)\b[^>]*>.*?</\1\s*>',
    re.IGNORECASE | re.DOTALL,
)
_HTML_TAG_RE = re.compile(r'<[^>]+>')
_HREF_ATTR_RE = re.compile(r'''\bhref\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))''', re.IGNORECASE)
_SAFE_LINK_RE = re.compile(r'^https?://\S+$', re.IGNORECASE)
_ALLOWED_TAGS = frozenset({
    'p', 'h2', 'h3', 'h4', 'ul', 'ol', 'li', 'strong', 'em', 'b', 'i', 'blockquote',
})

_SHOW_NOTES_SYSTEM_PROMPT = (
    "You write accurate, concise, skimmable podcast show notes in HTML. "
    "Use only the supplied episode details, chapters, and transcript. "
    "Never invent facts, guests, links, sponsors, or timestamps. "
    "Exclude advertisements and sponsor reads. "
    "Return only an HTML fragment using <h2>, <h3>, <p>, <ul>, <li>, <strong>, <em>, "
    "and safe https:// <a> links; omit markdown code fences, scripts, styles, images, "
    "and document wrapper tags."
)

_CHUNK_SUMMARY_SYSTEM_PROMPT = (
    "Summarize this podcast transcript excerpt into concise, factual bullet points "
    "preserving key topics, names, takeaways, and approximate [MM:SS] timestamps. "
    "Use only facts from the excerpt and omit advertisements or sponsor reads."
)


def _visible_text(raw: str | None) -> str:
    if not raw:
        return ''
    text = _DANGEROUS_BLOCK_RE.sub(' ', raw)
    text = strip_html(text)
    text = html_lib.unescape(text)
    return ' '.join(text.split())


def needs_generated_show_notes(
    description: str | None,
    content_encoded: str | None = None,
    *,
    min_chars: int = MIN_SUBSTANTIVE_SHOW_NOTES_CHARS,
) -> bool:
    """Return True when publisher show notes are missing or too thin to be useful."""
    candidates = [_visible_text(content_encoded), _visible_text(description)]
    richest = max(candidates, key=len, default='')
    without_urls = ' '.join(_URL_RE.sub(' ', richest).split())
    return len(without_urls) < min_chars


def compose_generated_show_notes(
    original_html: str | None,
    generated_html: str | None,
) -> str:
    """Append generated show notes below any existing publisher blurb, or serve them directly when empty."""
    gen = (generated_html or '').strip()
    orig = (original_html or '').strip()
    if not gen:
        return orig
    if not _visible_text(orig):
        return gen
    return f"{orig}\n\n<hr>\n{gen}"


def _sanitize_tag(match: re.Match) -> str:
    tag = match.group(0)
    inner = tag[1:-1].strip()
    if not inner or inner.startswith(('!', '?')):
        return ''
    closing = inner.startswith('/')
    body = inner[1:].strip() if closing else inner
    name = ''
    for ch in body:
        if ch.isalnum():
            name += ch.lower()
        else:
            break
    if not name:
        return ''
    if name == 'br':
        return '<br>'
    if name == 'a':
        if closing:
            return '</a>'
        href_match = _HREF_ATTR_RE.search(body)
        if not href_match:
            return ''
        href = (href_match.group(1) or href_match.group(2) or href_match.group(3) or '').strip()
        if not _SAFE_LINK_RE.match(href):
            return ''
        return f'<a href="{html_lib.escape(href, quote=True)}">'
    if name not in _ALLOWED_TAGS:
        return ''
    return f'</{name}>' if closing else f'<{name}>'


def sanitize_generated_show_notes(raw: str | None) -> str | None:
    """Strip fences and unsafe tags from model output; return None if no readable text remains."""
    if not raw or not raw.strip():
        return None
    cleaned = raw.strip()
    cleaned = _FENCE_START_RE.sub('', cleaned)
    cleaned = _FENCE_END_RE.sub('', cleaned)
    for _ in range(4):
        next_cleaned = _DANGEROUS_BLOCK_RE.sub(' ', cleaned)
        if next_cleaned == cleaned:
            break
        cleaned = next_cleaned
    cleaned = _HTML_COMMENT_RE.sub('', cleaned)
    cleaned = _HTML_TAG_RE.sub(_sanitize_tag, cleaned).strip()
    plain = _HTML_TAG_RE.sub(' ', cleaned).replace('&nbsp;', ' ').strip()
    return cleaned if plain else None


def _format_ts(seconds: float) -> str:
    total = int(max(0, seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_transcript_lines(segments: list[dict] | None) -> list[str]:
    """Render post-cut segments as `[MM:SS] text` lines."""
    lines: list[str] = []
    for seg in segments or ():
        if not isinstance(seg, dict):
            continue
        text = ' '.join(str(seg.get('text') or '').split())
        if not text:
            continue
        start = seg.get('start', 0.0)
        try:
            ts = _format_ts(float(start))
        except (TypeError, ValueError):
            ts = '00:00'
        lines.append(f"[{ts}] {text}")
    return lines


def chunk_transcript_lines(lines: list[str], max_chars: int = CHUNK_TRANSCRIPT_CHARS) -> list[str]:
    """Split formatted transcript lines into bounded chunks without dropping any part of the episode."""
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for line in lines:
        line_len = len(line) + 1
        if current and size + line_len > max_chars:
            chunks.append('\n'.join(current))
            current = [line]
            size = line_len
        else:
            current.append(line)
            size += line_len
    if current:
        chunks.append('\n'.join(current))
    return chunks


def _format_chapters_block(chapters: dict | list | None) -> str:
    entries = chapters.get('chapters') if isinstance(chapters, dict) else chapters
    if not isinstance(entries, list):
        return ''
    rows: list[str] = []
    for ch in entries:
        if not isinstance(ch, dict) or ch.get('hidden'):
            continue
        title = str(ch.get('title') or '').strip()
        start = ch.get('startTime')
        if not title or not isinstance(start, (int, float)):
            continue
        rows.append(f"- {_format_ts(start)} {title}")
    return '\n'.join(rows)


class ShowNotesGenerator:
    """Generate structured HTML show notes from post-cut transcript segments and chapters."""

    def __init__(self, llm_client=None):
        self._llm_client_override = llm_client

    def _client_for(self, route):
        if self._llm_client_override is not None:
            return self._llm_client_override
        if route is not None:
            from llm_route import client_for_route
            return client_for_route(route)
        from llm_client import get_llm_client
        return get_llm_client()

    def _call_model(
        self,
        *,
        system_prompt: str,
        prompt: str,
        max_tokens: int,
        slug: str | None,
        episode_id: str | None,
        call_label: str,
    ) -> str | None:
        from chapters_generator import get_chapters_model
        from llm_capabilities import PASS_CHAPTER_GENERATION
        from llm_client import ProviderRateLimitedError
        from llm_route import live_route_params
        from utils.llm_call import call_llm

        live = live_route_params('chapters')
        model = live.model if live.route else get_chapters_model()
        response, last_error = call_llm(
            llm_client=self._client_for(live.route),
            model=model,
            system_prompt=system_prompt,
            prompt=prompt,
            llm_timeout=live.timeout,
            max_retries=live.max_retries,
            max_tokens=max_tokens,
            temperature=0.2,
            slug=slug,
            episode_id=episode_id,
            call_label=call_label,
            pass_name=PASS_CHAPTER_GENERATION,
            phase_key='chapters',
            provider=live.provider,
            credential_slot=live.credential_slot,
        )
        if response is None:
            if isinstance(last_error, ProviderRateLimitedError):
                raise last_error
            return None
        return response

    def generate_show_notes(
        self,
        final_segments: list[dict] | None,
        *,
        podcast_name: str | None = None,
        episode_title: str | None = None,
        episode_description: str | None = None,
        chapters: dict | list | None = None,
        slug: str | None = None,
        episode_id: str | None = None,
    ) -> str | None:
        """Generate sanitized HTML show notes covering the entire post-cut episode."""
        lines = format_transcript_lines(final_segments)
        clean_desc = _visible_text(episode_description)[:MAX_DESCRIPTION_CHARS]
        if not lines and not clean_desc:
            return None

        chapters_block = _format_chapters_block(chapters)
        full_transcript = '\n'.join(lines)
        try:
            if len(full_transcript) <= SINGLE_PASS_TRANSCRIPT_CHARS:
                material_label = "Transcript (post-cut timeline)"
                material = full_transcript
            else:
                chunks = chunk_transcript_lines(lines, CHUNK_TRANSCRIPT_CHARS)
                part_summaries: list[str] = []
                for idx, chunk in enumerate(chunks, start=1):
                    chunk_prompt = (
                        f"Podcast: {(podcast_name or '').strip()}\n"
                        f"Episode: {(episode_title or '').strip()}\n"
                        f"Part {idx} of {len(chunks)}:\n\n{chunk}"
                    )
                    part = self._call_model(
                        system_prompt=_CHUNK_SUMMARY_SYSTEM_PROMPT,
                        prompt=chunk_prompt,
                        max_tokens=MAX_CHUNK_SUMMARY_TOKENS,
                        slug=slug,
                        episode_id=episode_id,
                        call_label=f"show notes chunk {idx}/{len(chunks)}",
                    )
                    if part and part.strip():
                        part_summaries.append(f"Part {idx}:\n{part.strip()}")
                if not part_summaries:
                    return None
                material_label = "Episode Outline from Full Transcript (post-cut timeline)"
                material = '\n\n'.join(part_summaries)

            prompt_parts = [
                "Write concise, well-structured HTML show notes for this podcast episode.",
                "Include a brief overview paragraph and a bulleted list of key topics/takeaways.",
                "When accurate [MM:SS] timestamps are available from the chapters or transcript, you may include them.",
                "",
            ]
            if podcast_name and podcast_name.strip():
                prompt_parts.append(f"Podcast: {podcast_name.strip()}")
            if episode_title and episode_title.strip():
                prompt_parts.append(f"Episode: {episode_title.strip()}")
            if clean_desc:
                prompt_parts.append(f"\nExisting Publisher Description (for names/links only):\n{clean_desc}")
            if chapters_block:
                prompt_parts.append(f"\nChapters (post-cut timeline):\n{chapters_block}")
            if material:
                prompt_parts.append(f"\n{material_label}:\n{material}")

            raw_html = self._call_model(
                system_prompt=_SHOW_NOTES_SYSTEM_PROMPT,
                prompt='\n'.join(prompt_parts),
                max_tokens=MAX_SHOW_NOTES_TOKENS,
                slug=slug,
                episode_id=episode_id,
                call_label="show notes generation",
            )
            return sanitize_generated_show_notes(raw_html)
        except Exception as e:
            from cancel import ProcessingCancelled, ProcessingOwnershipLost
            from config import ModelNotConfiguredError
            from llm_client import (
                LLMDisabledError,
                ProviderAccountChangedError,
                ProviderRateLimitedError,
            )
            if isinstance(e, (ProviderRateLimitedError, ProviderAccountChangedError,
                              ProcessingCancelled, ProcessingOwnershipLost)):
                raise
            if isinstance(e, (LLMDisabledError, ModelNotConfiguredError)):
                logger.info(f"[{slug}:{episode_id}] Show notes generation skipped: {e}")
                return None
            logger.warning(f"[{slug}:{episode_id}] Show notes generation failed: {e}")
            return None
