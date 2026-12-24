from __future__ import annotations

from nexus.prompt import system_prompt


def test_prompt_states_native_pdf_and_image_reading():
    prompt = system_prompt()

    assert "Native file reading" in prompt
    assert "Do not convert a PDF or image" in prompt
    assert "read_file returns text, and opens images/PDFs as native visual content" in prompt


def test_prompt_omits_audio_video_without_modalities():
    prompt = system_prompt()

    assert "listen to audio" not in prompt
    assert "watch video" not in prompt
    # Images/PDFs stay advertised unconditionally.
    assert "read images and PDFs directly" in prompt


def test_prompt_advertises_audio_only_when_listed():
    prompt = system_prompt(input_modalities=frozenset({"text", "audio"}))

    assert "listen to audio files directly with read_file" in prompt
    assert "watch video" not in prompt
    assert "plays audio files for you to hear" in prompt


def test_prompt_advertises_video_only_when_listed():
    prompt = system_prompt(input_modalities=frozenset({"text", "video"}))

    assert "watch video files directly with read_file" in prompt
    assert "listen to audio" not in prompt
    assert "plays video files for you to watch" in prompt


def test_prompt_advertises_both_and_text_only_omits_both():
    both = system_prompt(input_modalities=frozenset({"audio", "video"}))
    assert "listen to audio" in both
    assert "watch video" in both
    assert "plays audio and video files" in both

    text_only = system_prompt(input_modalities=frozenset({"text", "image"}))
    assert "listen to audio" not in text_only
    assert "watch video" not in text_only


def test_prompt_discourages_tmp_as_sandbox_scratch_space():
    prompt = system_prompt()

    assert "Do not use `/tmp`" in prompt
    assert "use /tmp for throwaway files" not in prompt
    assert "/workspace/work/" in prompt


def test_prompt_advertises_web_fetch_sections():
    prompt = system_prompt()

    assert "start_char" in prompt
    assert "section=" in prompt


def test_prompt_requires_python_for_complex_math():
    prompt = system_prompt()

    assert "Use Python for complex math" in prompt
    assert "write and run a short script in the sandbox" in prompt


def test_prompt_guides_clarifying_questions():
    prompt = system_prompt()

    assert "## Clarifying questions" in prompt
    assert "ask_questions" in prompt
    assert "wrong guess would be costly" in prompt
    assert "Batch every related question into ONE call" in prompt
    assert "do not also list them in your reply text" in prompt
    assert "do not re-ask the same questions" in prompt


def test_prompt_advertises_katex_math_support():
    prompt = system_prompt()

    assert "Maths is rendered with KaTeX" in prompt
    assert "$...$" in prompt
    assert "$$...$$" in prompt
    assert "\\$" in prompt
    assert "backtick code blocks" in prompt or "codesegments" in prompt
