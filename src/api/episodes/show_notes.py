"""On-demand show-notes regeneration route."""
import json
import logging

from api import api, error_response, get_database, json_response, limiter, log_request
from llm_client import ProviderRateLimitedError, require_llm
from show_notes_generator import ShowNotesGenerator

logger = logging.getLogger('podcast.api')


@api.route('/feeds/<slug>/episodes/<episode_id>/regenerate-show-notes', methods=['POST'])
@limiter.limit("10 per minute")
@log_request
def regenerate_show_notes(slug, episode_id):
    """Generate or refresh HTML show notes for a processed episode and rebuild its feed."""
    db = get_database()
    episode = db.get_episode(slug, episode_id)
    if not episode:
        return error_response('Episode not found', 404)
    require_llm('Show notes generation is unavailable while the LLM provider is set to None')

    final_segments = db.get_final_segments(slug, episode_id)
    if not final_segments and not (episode.get('description') or '').strip():
        return error_response('No transcript or description available for show notes generation', 400)

    podcast = db.get_podcast_by_slug(slug) or {}
    chapters_raw = db.get_chapters(slug, episode_id)
    chapters = None
    if isinstance(chapters_raw, str) and chapters_raw.strip():
        try:
            chapters = json.loads(chapters_raw)
        except ValueError:
            chapters = None
    elif isinstance(chapters_raw, dict):
        chapters = chapters_raw

    try:
        html = ShowNotesGenerator().generate_show_notes(
            final_segments,
            podcast_name=podcast.get('title'),
            episode_title=episode.get('title'),
            episode_description=episode.get('description'),
            chapters=chapters,
            slug=slug,
            episode_id=episode_id,
        )
    except ProviderRateLimitedError as e:
        return error_response(f'LLM provider is rate limited: {e}', 429)

    if not html:
        return error_response('Show notes generation returned no usable content', 502)

    db.save_generated_show_notes(slug, episode_id, html)
    try:
        from main_app.feeds import rebuild_served_rss
        rebuild_served_rss(slug, podcast=podcast)
    except Exception:
        logger.warning(f"[{slug}:{episode_id}] Saved generated show notes but RSS rebuild failed", exc_info=True)

    return json_response({'episodeId': episode_id, 'showNotes': html})
