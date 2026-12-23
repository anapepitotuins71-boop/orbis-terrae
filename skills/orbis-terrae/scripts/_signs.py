"""Sign retrieval. Only letter/digit fragments enter the remote regex.
Local scores are similarities, not probabilities or evidence of camera position.
"""
import math
import re
import unicodedata

KEYS = "^(name(:.*)?|alt_name|old_name|brand|operator|addr:.*)$"
SEP = "[[:space:][:punct:]]*"
THRESHOLD = .80  # initial development sweep
FOLD = str.maketrans("łđøðıæœßς", "ldodiaoßσ")
ROMAN = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                 "a b v g d e yo zh z i y k l m n o p r s t u f kh ts ch sh shch - y - e yu ya".split()))
ROMAN.update(zip("αβγδεζηθικλμνξοπρστυφχψω", "a v g d e z i th i k l m n x o p r s t y f ch ps o".split()))
CONFUSIONS = ("ilt1", "o0", "s5", "b8", "z2")
CLASSES = {c: group for group in CONFUSIONS for c in group}
for c in "áàâãäåāăąçćčďèéêëēėęěğģíìîïīįłńňñóòôõöőøŕřśşšșťțùúûüűūůýÿźżžάέήίϊόύϋώ":
    key = unicodedata.normalize("NFD", c.translate(FOLD))[0]
    CLASSES[key] = CLASSES.get(key, key) + c
CLASSES["i"] += "ıİ"
CLASSES["l"] += "ł"
CLASSES["σ"] = "σς"


def fold(text):
    # Recompose Hangul after removing marks.
    s = unicodedata.normalize("NFD", unicodedata.normalize("NFKC", text).casefold())
    return unicodedata.normalize("NFC", "".join(c for c in s if not unicodedata.combining(c))).translate(FOLD)


def tokens(text):
    return re.findall(r"[^\W_]+", fold(text))


def roman(s):
    return "".join(ROMAN.get(c, c) for c in s).replace("-", "")


def readings(items, limit):
    kept, rejected, seen = [], [], set()
    for item in items:
        text = item.get("text") if isinstance(item, dict) else None
        if not isinstance(text, str):
            rejected.append(dict(reason="missing text"))
            continue
        words = tokens(text)
        key = "".join(words)
        letters = sum(c.isalpha() for c in key)
        dense = bool(re.search("[ぁ-ヿ一-鿿가-힣]", key))
        conf, agree = item.get("conf", 1), item.get("agree", 1)
        reason = None
        if len(text) > 80 or len(key) > 80:
            reason = "too long"
        elif letters < (3 if dense else 4):
            reason = "too few letters"
        elif letters < .55*sum(not c.isspace() for c in text):
            reason = "too many symbols"
        elif not isinstance(conf, (float, int)) or not 0 <= conf <= 1 or not isinstance(agree, int) or agree < 1:
            reason = "invalid confidence or agreement"
        elif conf < (.35 if agree >= 2 else .52):
            reason = "uncertain single pass" if agree == 1 else "low confidence"
        elif key in seen:
            reason = "duplicate"
        elif len(kept) >= limit:
            reason = "term budget"
        if reason:
            rejected.append(dict(text=text, reason=reason))
        else:
            seen.add(key)
            kept.append(dict(text=text, words=words, key=key, conf=conf, agree=agree))
    return kept, rejected


def fragment(s):
    # Delimiters, accents and confusable glyphs. Bound expansion on long inputs.
    out = []
    for token in re.findall("rn|cl|.", s):
        if token in ("rn", "m"):
            out.append("(rn|m)")
        elif token in ("cl", "d"):
            out.append("(cl|d)")
        elif token in CLASSES:
            out.append("["+CLASSES[token]+"]")
        else:
            out.append(token)
    return SEP.join(out)


def patterns(terms):
    parts = {}
    for term in terms:
        key = term["key"]
        for s in dict.fromkeys((key, roman(key))):
            if len(s) < 3:
                continue
            n = len(s)
            dense = bool(re.search("[ぁ-ヿ一-鿿가-힣]", s))
            if n < (6 if dense else 9):
                parts[fragment(s)] = True
                continue
            # At least two of three non-overlapping pieces. One common street
            # prefix alone can otherwise fill the entire response cap.
            size = min(6, n//3)
            starts = (0, (n-size)//2, n-size)
            for i, j in ((0, 1), (0, 2), (1, 2)):
                x, y = starts[i], starts[j]
                gap = min(110, 2*(y-x-size)+5)
                parts[fragment(s[x:x+size])+f".{{0,{gap}}}"+fragment(s[y:y+size])] = True
    return "("+"|".join(parts)+")"


def distance(a, b):
    """Weighted Levenshtein with 1:2 glyph merges. Three rows of memory."""
    if a == b:
        return 0
    prev = list(range(len(b)+1))
    prev2 = None
    for i, x in enumerate(a, 1):
        row = [i]
        for j, y in enumerate(b, 1):
            cost = 0 if x == y else (.2 if y in CLASSES.get(x, "") or x in CLASSES.get(y, "") else 1)
            v = min(prev[j]+1, row[-1]+1, prev[j-1]+cost)
            if i > 1 and (a[i-2:i], y) in (("rn", "m"), ("cl", "d")):
                v = min(v, prev2[j-1]+.2)
            if j > 1 and (b[j-2:j], x) in (("rn", "m"), ("cl", "d")):
                v = min(v, prev[j-2]+.2)
            row.append(v)
        prev2, prev = prev, row
    return prev[-1]


def similarity(term, value):
    k = term["key"]
    words = tokens(value)
    target = "".join(words)
    if not target or len(target)>160:
        return 0
    if k == target:
        return 1.
    segments = [target]
    # Permit the whole sign inside a longer official name, only at word boundaries.
    if len(k) >= 8 and len(target)>len(k)+2:
        for i in range(len(words)):
            s = ""
            for w in words[i:]:
                s += w
                if len(s)>len(k)+1:
                    break
                if abs(len(s)-len(k)) <= 1:
                    segments.append(s)
    best = 0.
    for s in set(segments):
        penalty = 0 if s==target else .085
        if min(len(s), len(k)) < .64*max(len(s), len(k)):
            continue
        if k == s:
            best = max(best, 1-penalty)
            continue
        sim = 1-distance(k, s)/max(len(k), len(s))
        if roman(k) == roman(s) and len(roman(k))>=5:
            sim = max(sim, .96)
        best = max(best, sim-penalty)
    if len(term["words"]) >= 2 and len(words)>=2:
        a, b = set(term["words"]), set(words)
        best = max(best, .95*2*len(a & b)/(len(a)+len(b)))
    return best


def score(terms, tags):
    best = (0, "", "", "")
    for term in terms:
        for key, raw in tags.items():
            for value in raw.split(";"):
                sim = similarity(term, value)
                if term["agree"] < 2:
                    sim -= .025
                sim -= .06*(1-term["conf"])
                best = max(best, (round(sim, 5), term["text"], key, value))
    return best


def tiles(box):
    s, w, n, e = box
    for left, right in ([(w, e)] if e>w else [(w, 180.), (-180., e)]):
        if left == right:
            continue
        ny, nx = math.ceil(n-s), math.ceil(right-left)
        ys = [s]+[s+i*(n-s)/ny for i in range(1, ny)]+[n]
        xs = [left]+[left+i*(right-left)/nx for i in range(1, nx)]+[right]
        for a, b in zip(ys, ys[1:]):
            for x, y in zip(xs, xs[1:]):
                yield [a, x, b, y]


def query(tile, regex):
    coords = ",".join(map(str, tile))
    return f'[out:json][timeout:60];(nwr[~"{KEYS}"~"{regex}",i]({coords}););out center 501;'


def record(board_path, snapshot, parent, origin, source, hits):
    """Point evidence never propagates up to the city. Identical origins collapse in board._scores."""
    import board
    if board._load(board_path) != snapshot:
        raise SystemExit("Board changed during search. Review it and retry.")
    if not board._digest(source):
        raise SystemExit("Cannot read the OCR evidence file.")
    clue_ids = {}
    for hit in hits:
        text = hit["reading"]
        if text not in clue_ids:
            kid = next((k for k, c in snapshot["clues"].items()
                        if c.get("origin") == origin and c.get("text") == text
                        and c.get("kind") == "sign" and c.get("sha256") == board._digest(source)), None)
            if kid is None:
                kid = f"K{len(snapshot['clues'])+1}"
                while kid in snapshot["clues"]:
                    kid = f"K{int(kid[1:])+1}"
                clue = dict(text=text, kind="sign", status="read", file=str(source), origin=origin,
                            source="OCR sign, reviewed with --apply", used=True)
                board._stamp_file(clue)
                snapshot["clues"][kid] = clue
            clue_ids[text] = kid
        name = f"OSM {hit['osm']}"
        candidates = snapshot["candidates"]
        if name in candidates:
            c = candidates[name]
            if c.get("osm") != hit["osm"] or c["level"] != "point" or c.get("status") == "excluded":
                raise SystemExit(f"Cannot replace existing or excluded candidate {name}.")
        else:
            y, x = hit["center"]
            candidates[name] = dict(level="point", status="open", parent=parent, osm=hit["osm"],
                                    bbox=[y, x, y, x], scan_bbox=None, prior=1., note=hit["value"])
        ev = dict(clue=clue_ids[text], candidate=name, scope="point", lr=hit["lr"],
                  why=f"{hit['field']}={hit['value']} (sign similarity {hit['score']:.3f})",
                  file=str(source), cmd="osm.py ocr")
        board._stamp_file(ev)
        board._put_evidence(snapshot, ev)
    if hits:
        board._log(snapshot, f"OCR sign {origin}: {len(hits)} point hypotheses")
        board._save(board_path, snapshot)
