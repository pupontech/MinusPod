"""Unit tests for MinusPod server-side show-notes generation and RSS composition."""
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

SRC = str(Path(__file__).resolve().parents[2] / 'src')
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from chapter_notes import compose_item_description
from show_notes_generator import (
    ShowNotesGenerator,
    chunk_transcript_lines,
    compose_generated_show_notes,
    format_transcript_lines,
    needs_generated_show_notes,
    sanitize_generated_show_notes,
)


def test_needs_generated_show_notes_detects_empty_and_thin_blurbs():
    assert needs_generated_show_notes(None, None) is True
    assert needs_generated_show_notes("", "") is True
    assert needs_generated_show_notes("<p>Support us at https://patreon.com/show</p>") is True

    rich = "<p>" + ("Detailed discussion of distributed systems and podcast audio pipelines. " * 4) + "</p>"
    assert needs_generated_show_notes(rich) is False
    assert needs_generated_show_notes("Short", rich) is False


def test_compose_generated_show_notes_appends_when_a_bit_is_there():
    gen = "<h2>Summary</h2><p>Full episode overview.</p>"

    # Empty or whitespace-only original -> serve generated directly (no leading <hr>)
    assert compose_generated_show_notes("", gen) == gen
    assert compose_generated_show_notes("<p>   </p>", gen) == gen

    # Short publisher blurb present -> preserve it and append generated notes below <hr>
    orig = "<p>Support us on Patreon!</p>"
    combined = compose_generated_show_notes(orig, gen)
    assert combined == f"{orig}\n\n<hr>\n{gen}"

    # No generated notes -> return original unchanged
    assert compose_generated_show_notes(orig, None) == orig


def test_compose_item_description_shifts_original_only_not_generated():
    cuts = json.dumps([{'start': 60.0, 'end': 120.0}])
    # Original has 03:00 (180s) -> shifts by -60s to 02:00.
    # Generated already has post-cut 05:00 -> must NOT be shifted to 04:00!
    orig = "<p>03:00 Original topic</p>"
    gen = "<h2>Highlights</h2><ul><li>05:00 Generated topic</li></ul>"
    result = compose_item_description(
        orig, cuts, None, replacement_duration=0.0, generated_show_notes=gen,
    )
    assert "02:00 Original topic" in result
    assert "05:00 Generated topic" in result
    assert "<hr>" in result


def test_sanitize_generated_show_notes_strips_fences_and_unsafe_markup():
    raw = """```html
    <h2>Topics</h2>
    <p>Visit <a href="https://example.com/a">site</a> and <strong>enjoy</strong>.</p>
    <script>alert(1)</script>
    <a href="javascript:alert(1)">bad</a>
    <img src="https://example.com/x.png" onerror="alert(1)">
    ```"""
    cleaned = sanitize_generated_show_notes(raw)
    assert cleaned is not None
    assert "<h2>Topics</h2>" in cleaned
    assert '<a href="https://example.com/a">site</a>' in cleaned
    assert "<strong>enjoy</strong>" in cleaned
    assert "script" not in cleaned.lower()
    assert "javascript:" not in cleaned.lower()
    assert "<img" not in cleaned.lower()
    assert sanitize_generated_show_notes("<script>alert(1)</script>") is None


def test_chunk_transcript_lines_covers_full_long_episode_without_truncation():
    segments = [
        {'start': i * 60.0, 'end': (i + 1) * 60.0, 'text': f'Topic segment {i} ' + ('word ' * 30)}
        for i in range(120)
    ]
    lines = format_transcript_lines(segments)
    chunks = chunk_transcript_lines(lines, max_chars=4_000)
    assert len(chunks) >= 3
    assert '[00:00] Topic segment 0' in chunks[0]
    assert '[1:59:00] Topic segment 119' in chunks[-1]


def test_generator_single_pass_and_map_reduce():
    gen = ShowNotesGenerator(llm_client=object())
    calls = []

    def fake_call_model(self, *, system_prompt, prompt, max_tokens, slug, episode_id, call_label):
        calls.append((call_label, prompt))
        if call_label.startswith('show notes chunk'):
            return '- [00:00] Chunk summary'
        return '<h2>Overview</h2><p>Great episode.</p>'

    with patch.object(ShowNotesGenerator, '_call_model', fake_call_model):
        short_segments = [{'start': 0.0, 'text': 'Hello world and welcome to the show.'}]
        html = gen.generate_show_notes(
            short_segments,
            podcast_name='Test Pod',
            episode_title='Ep 1',
            chapters={'chapters': [{'startTime': 0, 'title': 'Intro'}]},
        )
        assert html == '<h2>Overview</h2><p>Great episode.</p>'
        assert len(calls) == 1
        assert 'Chapters (post-cut timeline):' in calls[0][1]

        calls.clear()
        long_segments = [
            {'start': i * 30.0, 'text': f'Segment {i} ' + ('details ' * 80)}
            for i in range(60)
        ]
        html_long = gen.generate_show_notes(
            long_segments,
            podcast_name='Long Pod',
            episode_title='Ep 2',
        )
        assert html_long == '<h2>Overview</h2><p>Great episode.</p>'
        assert len(calls) > 2
        assert calls[-1][0] == 'show notes generation'
        assert 'Episode Outline from Full Transcript' in calls[-1][1]
