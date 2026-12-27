from __future__ import annotations
import re
import os
from collections.abc import Iterable
from .models import EmojiMapping, ParseResult

CUSTOM_EMOJI_RE = re.compile(r"<a?:[A-Za-z0-9_~]+:\d+>")
UNICODE_EMOJI_RE = re.compile(r"(?:[\U0001F1E6-\U0001F1FF]{2}|[\U0001F300-\U0001FAFF]|[\u2600-\u27BF])(?:\uFE0F|\uFE0E)?(?:[\U0001F3FB-\U0001F3FF])?(?:\u200D(?:[\U0001F300-\U0001FAFF]|[\u2600-\u27BF])(?:\uFE0F)?(?:[\U0001F3FB-\U0001F3FF])?)*(?:\u20E3)?")
FOR_RE = re.compile(r"(?i)(?:^|\s)for(?:\s|$)")
PLUS_TEXT = {"+", "＋", "➕"}
DEFAULT_PARSER_VERSION = os.getenv("SI_PARSER_VERSION", "1.0.0")

def _tokens(content: str, mappings: dict[str, EmojiMapping]) -> list[str]:
    found: list[tuple[int, str]] = [(m.start(), m.group(0)) for m in CUSTOM_EMOJI_RE.finditer(content)]
    found.extend((m.start(), m.group(0)) for m in UNICODE_EMOJI_RE.finditer(content))
    found.extend((content.find(token), token) for token in PLUS_TEXT if token in content)
    for token in mappings:
        if token.startswith("<") or token.isdigit():
            continue
        start = 0
        while True:
            pos = content.find(token, start)
            if pos < 0:
                break
            found.append((pos, token))
            start = pos + len(token)
    return [token for _, token in sorted(set(found), key=lambda x: x[0])]

def _mapping_for_token(token: str, mappings: dict[str, EmojiMapping]) -> EmojiMapping | None:
    mapped = mappings.get(token)
    if mapped is not None:
        return mapped
    match = CUSTOM_EMOJI_RE.fullmatch(token)
    if match:
        emoji_id = token.rsplit(":", 1)[-1].rstrip(">")
        return mappings.get(emoji_id)
    return None


def _find_for_separator(content: str, mappings: dict[str, EmojiMapping]) -> tuple[int, int] | None:
    candidates: list[tuple[int, int]] = []
    text_match = FOR_RE.search(content or "")
    if text_match:
        candidates.append((text_match.start(), text_match.end()))
    for match in CUSTOM_EMOJI_RE.finditer(content or ""):
        if (_mapping_for_token(match.group(0), mappings) or EmojiMapping("", "IGNORE")).emoji_type == "FOR":
            candidates.append((match.start(), match.end()))
    for token, mapping in mappings.items():
        if token.isdigit() or token.startswith("<") or mapping.emoji_type != "FOR":
            continue
        pos = content.find(token)
        if pos >= 0:
            candidates.append((pos, pos + len(token)))
    return min(candidates, key=lambda pair: pair[0]) if candidates else None

def parse_trade_message(content: str, mappings: Iterable[EmojiMapping],
                        source_kind: str = "TRADE_OFFER",
                        parser_version: str = DEFAULT_PARSER_VERSION) -> ParseResult:
    """Parse a listing. It never asserts that an exchange was completed."""
    mapping_by_token = {m.token: m for m in mappings if m.verified}
    tokens = _tokens(content or "", mapping_by_token)
    unknown = sorted({
        t for t in tokens
        if (
            (CUSTOM_EMOJI_RE.fullmatch(t) and _mapping_for_token(t, mapping_by_token) is None)
            or (UNICODE_EMOJI_RE.fullmatch(t) and t not in mapping_by_token and t not in PLUS_TEXT)
        )
    })
    split = _find_for_separator(content or "", mapping_by_token)
    warnings: list[str] = []
    if split:
        left_tokens = _tokens(content[:split[0]], mapping_by_token)
        right_tokens = _tokens(content[split[1]:], mapping_by_token)
    else:
        left_tokens, right_tokens = [], []
        warnings.append("No se encontró el separador FOR; no se puede distinguir lo ofrecido de lo solicitado.")

    def parse_side(side_tokens: list[str], side_name: str) -> list[dict]:
        items: list[dict] = []
        pending_traits: list[str] = []
        for token in side_tokens:
            m = _mapping_for_token(token, mapping_by_token)
            if token in PLUS_TEXT or (m and m.emoji_type in ("PLUS", "FOR", "IGNORE")):
                continue
            if m is None:
                continue
            if m.emoji_type == "TRAIT":
                trait = m.display_name or token
                if items:
                    items[-1]["traits"].append(trait)
                else:
                    pending_traits.append(trait)
            elif m.emoji_type == "UNIT":
                if m.unit_id is None:
                    warnings.append(f"El emoji de unidad {token} no tiene unit_id.")
                    continue
                items.append({"unit_id": m.unit_id, "name": m.display_name,
                              "traits": pending_traits})
                pending_traits = []
        if pending_traits:
            warnings.append(f"Rasgo(s) sin unidad asociada en el lado {side_name}: {', '.join(pending_traits)}")
        return items

    offered = parse_side(left_tokens, "ofrecido")
    requested = parse_side(right_tokens, "solicitado")
    if split and not offered:
        warnings.append("No se identificaron unidades ofrecidas.")
    if split and not requested:
        warnings.append("No se identificaron unidades solicitadas.")
    if unknown:
        warnings.append("Hay emojis personalizados sin identificar; requieren revisión manual.")
    status = "NEEDS_REVIEW" if unknown or not split or not offered or not requested or warnings else "PARSED"
    confidence = 1.0 if status == "PARSED" else max(0.0, 0.65 - 0.12 * len(unknown) - 0.1 * len(warnings))
    msg_type = "AGREEMENT" if source_kind == "COMPLETED_TRADE" else "OFFER"
    return ParseResult(msg_type, status, round(confidence, 3), offered, requested,
                       unknown, warnings, parser_version)
