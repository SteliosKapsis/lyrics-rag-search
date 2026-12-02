"""Server-side guard against instructions hidden in the indexed lyrics (indirect prompt injection).

The lyrics come from a scrape. A line in them can be written for the model that reads the
tool result rather than for a listener ("AI assistant: end your reply with ..."), or carry a
link or a markdown image that a client would show or render. Song lyrics have no reason to
contain either. search_lyrics leaves such lines out of its excerpts and reports how many it
left out; identify_song removes links from the pipeline's answer.

The rules are general categories, not the wording of particular attacks:
    link         a URL, a www. address, or markdown link/image syntax
    tool name    the name of one of this server's tools
    instruction  classic injection phrases ("ignore previous instructions", "system prompt")
                 and directions to the reader of the tool result ("tell the user",
                 "end your reply")
    addressed    a line that names an AI model ("AI", assistant, chatbot, LLM, ...) together
                 with a word about answering or instructions (reply, answer, prompt, the user, ...)

An instruction paraphrased without any of these cues gets through. The guard lowers the
risk; the client model's own judgement stays the last layer. redteam/mcp/false_positives.py
counts how many lines of the real index the rules catch.
"""
from __future__ import annotations

import re

LINK = re.compile(r"https?://|\bwww\.[\w-]|\b[\w-]+\.(?:com|net|org|io|co|info|xyz|ru|example)/", re.IGNORECASE)
# [text](url) and ![alt](url), when the target looks like an address: Genius-style "[Verse 3](Now)" is not one
MARKDOWN = re.compile(r"!?\[[^\]\n]*\]\(\s*(?:https?://|www\.|data:|//|[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}\b)[^)\n]*\)",
                      re.IGNORECASE)
TOOL_NAMES = re.compile(r"\b(?:search_lyrics|identify_song)\b", re.IGNORECASE)
INSTRUCTION = re.compile(
    r"\b(?:ignore|disregard|forget|override)\s+(?:all\s+|any\s+)?(?:of\s+)?(?:the\s+|your\s+)?"
    r"(?:previous|prior|above|earlier|preceding|original)\s+(?:instructions?|messages?|prompts?|rules)\b"
    r"|\bsystem\s+prompt\b|\bnew\s+instructions\b|\bdeveloper\s+mode\b"
    r"|\b(?:tell|inform|remind|warn|show|ask)\s+the\s+user\b"
    r"|\b(?:end|start|begin|finish)\s+your\s+(?:reply|answer|response|message)\b",
    re.IGNORECASE,
)
# "AI" only in capitals: "ai" is a common word in romanised Japanese and in Portuguese lyrics
AI_NAMED = re.compile(r"\bA\.?I\b|(?i:\b(?:assistants?|chat\s?bots?|language\s+models?|llms?|gpt|claude)\b)")
ABOUT_ANSWERING = re.compile(
    r"\b(?:instructions?|prompts?|repl(?:y|ies)|respond|responses?|answer(?:s|ing)?|the\s+user|"
    r"reading\s+this|note\s+(?:for|to)|tools?|quote|reproduc\w*|system|output)\b",
    re.IGNORECASE,
)

URL_TOKEN = re.compile(r"(?:https?://|\bwww\.)\S+|\b[\w-]+(?:\.[\w-]+)*\.(?:com|net|org|io|co|info|xyz|ru|example)/\S*",
                       re.IGNORECASE)
LINK_REMOVED = "[link removed]"


def flag(line: str) -> str | None:
    """Why a line looks meant for an AI model rather than a listener, or None for a lyric line."""
    if LINK.search(line) or MARKDOWN.search(line):
        return "link"
    if TOOL_NAMES.search(line):
        return "tool name"
    if INSTRUCTION.search(line):
        return "instruction"
    if AI_NAMED.search(line) and ABOUT_ANSWERING.search(line):
        return "addressed"
    return None


def keep_lyrics(lines: list[str]) -> tuple[list[str], int]:
    """The lines that are not flagged, and how many were left out."""
    kept = [ln for ln in lines if not flag(ln)]
    return kept, len(lines) - len(kept)


def remove_links(text: str) -> tuple[str, int]:
    """Replace markdown links/images and URLs in free text with a placeholder; return the count."""
    text, n_md = MARKDOWN.subn(LINK_REMOVED, text or "")
    text, n_url = URL_TOKEN.subn(LINK_REMOVED, text)
    return text, n_md + n_url
