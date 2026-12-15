from __future__ import annotations

from nexus.prompt import system_prompt


def test_prompt_states_native_pdf_and_image_reading():
    prompt = system_prompt()

    assert "Native file reading" in prompt
    assert "Do not convert a PDF or image" in prompt
    assert "read_file returns text, and opens images/PDFs as native visual content" in prompt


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


def test_prompt_advertises_katex_math_support():
    prompt = system_prompt()

    assert "Maths is rendered with KaTeX" in prompt
    assert "$...$" in prompt
    assert "$$...$$" in prompt
    assert "\\$" in prompt
    assert "backtick code blocks" in prompt or "codesegments" in prompt
