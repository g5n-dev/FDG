"""Compare imported speech to a human revision, independent of contract outcomes."""

from unicodedata import category

# Bound both the per-character bit-mask dictionary (including all-unique
# ideographs) and the work per request. Identical ends are removed first.
MAX_PATTERN = 8192
MAX_PRODUCT = 64_000_000


def _text(segments):
    """Ignore Unicode punctuation (including Chinese marks), case and space.

    Keep numbers and symbols such as + and ¥. Segment boundaries do not
    contribute characters or edits.
    """
    return "".join(
        ch
        for part in segments
        for ch in part["text"].casefold()
        if not ch.isspace() and not category(ch).startswith("P")
    )


def _distance(a: str, b: str) -> int | None:
    """Exact unit-cost Levenshtein distance via Myers' bit-vector recurrence."""
    if len(a) > len(b):
        a, b = b, a
    start, end = 0, len(a)
    while start < end and a[start] == b[start]:
        start += 1
    while end > start and a[end - 1] == b[end - 1 + len(b) - len(a)]:
        end -= 1
    a, b = a[start:end], b[start : end + len(b) - len(a)]
    size = len(a)
    if not size:
        return len(b)
    if size > MAX_PATTERN or size * len(b) > MAX_PRODUCT:
        return None

    masks: dict[str, int] = {}
    for i, char in enumerate(a):
        masks[char] = masks.get(char, 0) | (1 << i)
    # Each bit records a unit difference between neighboring DP cells.
    # Mask complements because Python integers have unlimited sign extension.
    full, high = (1 << size) - 1, 1 << (size - 1)
    pos, neg, distance = full, 0, size
    for char in b:
        eq = masks.get(char, 0)
        vertical = eq | neg
        horizontal = (((eq & pos) + pos) ^ pos) | eq
        plus = neg | ~(horizontal | pos)
        minus = pos & horizontal
        distance += bool(plus & high) - bool(minus & high)
        plus = ((plus << 1) | 1) & full
        minus <<= 1
        pos = (minus | ~(vertical | plus)) & full
        neg = plus & vertical
    return distance


def _roles(original: list[dict], reference: list[dict]) -> tuple[int, int]:
    # Sweep half-open intervals rather than sampling the audio clock. An
    # overlapping pair matches only when both active speaker sets agree.
    events = []
    for track, segments in enumerate((original, reference)):
        for part in segments:
            speaker = part["speaker"]
            events.append((part["start_ms"], track, speaker, 1))
            events.append((part["end_ms"], track, speaker, -1))
    active: list[dict[str, int]] = [{}, {}]
    last = voiced = matched = 0
    for at, track, speaker, delta in sorted(events):
        if at > last and (active[0] or active[1]):
            voiced += at - last
            if active[0].keys() == active[1].keys():
                matched += at - last
        group = active[track]
        group[speaker] = group.get(speaker, 0) + delta
        if not group[speaker]:
            del group[speaker]
        last = at
    return matched, voiced


def compare(original_segments, labelled_segments):
    """CER uses the revised text as reference and can exceed 100% for insertions."""
    original = _text(original_segments)
    reference = _text(labelled_segments)
    characters = len(reference)
    edits = _distance(original, reference)
    matched, voiced = _roles(original_segments, labelled_segments)
    reasons = []
    if not characters:
        reasons.append("人工修订去除标点和空白后没有可比字符，字错率不可计算。")
    elif edits is None:
        reasons.append("转写差异过长，超过精确计算上限，未计算字错率。")
    if not voiced:
        reasons.append("没有可比较的发声时段，说话人一致率不可计算。")
    return {
        "cer": 100 * edits / characters if characters and edits is not None else None,
        "edits": edits,
        "characters": characters,
        "role_accuracy": 100 * matched / voiced if voiced else None,
        "matched_ms": matched,
        "voiced_ms": voiced,
        "reason": "".join(reasons),
    }
