"""PP-OCRv5 text reader on onnxruntime, one recognizer per writing system.

RapidOCR ships one Chinese/English model, so Greek, Cyrillic, Thai, Korean, Arabic, Devanagari, Tamil and Telugu signs came out as
Latin look-alikes or not at all, and accents were lost. This reader finds the text lines once (PP-OCRv5 mobile detector), reads each
line with the default model and with every script model, and keeps the reading of the script the line is written in.

Models: PaddlePaddle's official ONNX exports on Hugging Face (Apache-2.0, ~8 MB each, ~105 MB in all), downloaded on first use to
$ORBIS_MODELS or ~/.cache/orbis-terrae/ppocr, pinned by SHA-256. Needs numpy, opencv-python-headless, pyclipper, onnxruntime.
"""
from __future__ import annotations

import hashlib
import math
import os
import re
import sys
from pathlib import Path

HF = "https://huggingface.co/PaddlePaddle/{repo}/resolve/main/{file}"
# key -> (Hugging Face repo, sha256 of inference.onnx, sha256 of inference.yml (recognizers: it holds the character list))
MODELS = {
    "det": ("PP-OCRv5_mobile_det_onnx", "a431985659dc921974177a95adcfbb90fd9e51989a5e04d70d0b75f597b6e61d", None),
    "main": ("PP-OCRv5_mobile_rec_onnx", "da72dc72ca4dc220df0dfde68c1dedc31c58d3e76a25871122e5056227d50092", "5dfeb2777f6d0db8177d8128a8acfcf6e6276dc4ac73ea3bf0dc06d6a5e85d8e"),
    "latin": ("latin_PP-OCRv5_mobile_rec_onnx", "7888113072263cb471b93f66dd5e2ad70548dc526fa1ace760d0d973dd121498", "0bbe984570f597af3638e50bdf2e8276f3ab26a61966096538b3b0d1849f5c84"),
    "cyrillic": ("cyrillic_PP-OCRv5_mobile_rec_onnx", "5371ee1ddaa7983cc62d0818d99e982b6804638c85e4f960d59a574094e172e5", "5c76cc91fa98410178a09f498db10050d0ec1634a660053d3005ab7be581f501"),
    "greek": ("el_PP-OCRv5_mobile_rec_onnx", "2acf17fcaea2bc81b878e311e6263b8885f48bb03796f75f9f30ed3242bbaa6d", "17d85b2fe2d2f24cd4ab07bcbc33e0c126859b956ced36e281dc65e2d0c1f0bf"),
    "korean": ("korean_PP-OCRv5_mobile_rec_onnx", "92f0b7785e64fc9090106a241cf4c1eb97472824558272751b88a2a4476d3a08", "f757fa1c40e99edcf27e9cce879b93eb2a51fa46f5ef39095689b8c37dd75998"),
    "thai": ("th_PP-OCRv5_mobile_rec_onnx", "27618be66018f8598ac0a526a593f9f1cebf794e7eded93428e8fb016e537f5f", "f6ba7fefc38ca1ff398ddafa75d67d16e0b3757c4e6c833adffee98a981766c9"),
    "arabic": ("arabic_PP-OCRv5_mobile_rec_onnx", "799113ebf267fbe742deb99eb36e8d42c9ddc5291ceacf92add41b4d52a59110", "21368419e6c016c31db55d316d59e11c128e1913e6e6fe10287084710043d3a6"),
    "devanagari": ("devanagari_PP-OCRv5_mobile_rec_onnx", "cb789212ce96c69d3e74728ae4309d179281d68cb3945d0616b67cafab41c986", "9bd172dd26440c8ce94d1cde5d5baea6aefdc7cf3c5c8492e0beedef656d4e54"),
    "tamil": ("ta_PP-OCRv5_mobile_rec_onnx", "c6d2b682d2a0ea4cb1fccdba295976f93fd439964d16cdc666cadef531accbee", "88a28f5a1bb30cabe38a0985cb5e6619fa4f0c7c78e57a08274674228c5219a6"),
    "telugu": ("te_PP-OCRv5_mobile_rec_onnx", "8238bfc46d4cffe720ed6706e3842802467343497428693ff2bfb4e6b3caa36b", "acebbe53f1831bf28ddfed75aedf58225d7aa5d09100c1d5a9140a2a53b137ce"),
}
MAIN = "main"
# the characters that prove a reading belongs to a script model (a Latin word read by the Greek model proves nothing)
OWN = {
    "cyrillic": re.compile(r"[Ѐ-ӿԀ-ԯ]"), "greek": re.compile(r"[Ͱ-Ͽἀ-῿]"), "korean": re.compile(r"[가-힯ᄀ-ᇿ㄰-㆏]"),
    "thai": re.compile(r"[฀-๿]"), "arabic": re.compile(r"[؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]"), "devanagari": re.compile(r"[ऀ-ॿ]"),
    "tamil": re.compile(r"[஀-௿]"), "telugu": re.compile(r"[ఀ-౿]"),
}
# requested language → script model
LANG_MODEL = {**dict.fromkeys(("ru", "uk", "be", "bg", "mk", "sr", "kk", "ky", "mn", "tg"), "cyrillic"), "el": "greek", "ko": "korean",
              "th": "thai", **dict.fromkeys(("ar", "fa", "ur"), "arabic"), **dict.fromkeys(("hi", "ne", "mr"), "devanagari"),
              "ta": "tamil", "te": "telugu",
              **dict.fromkeys(("fr", "es", "pt", "de", "it", "tr", "pl", "vi", "cs", "sk", "ro", "hu", "hr", "sl", "lt", "lv", "et", "ca",
                               "eu", "gl", "sv", "no", "da", "fi", "nl", "az", "uz", "sq", "id", "ms", "is"), "latin")}
MAIN_LANGS = {"zh-Hans", "zh-Hant", "en", "ja"}
LOOKALIKE = {"greek": "cyrillic", "cyrillic": "greek"}
OWN_MIN_CHARS, OWN_MIN_SHARE, OWN_MIN_CONF = 2, 0.5, 0.80
REC_H, REC_MAX_W, DET_LONG = 48, 1600, 2560
SURE = 0.985            # a Latin reading this sure, of 4 letters or more, is not tried against the other alphabets


def cache_dir() -> Path:
    base = os.environ.get("ORBIS_MODELS")
    return Path(base).expanduser() if base else Path.home() / ".cache" / "orbis-terrae" / "ppocr"


def _fetch(key: str, file: str, sha: str) -> Path:
    from _net import fetch_bytes
    repo = MODELS[key][0]
    dst = cache_dir() / repo / file
    if dst.exists() and hashlib.sha256(dst.read_bytes()).hexdigest() == sha:
        return dst
    print(f"Downloading OCR model {repo}/{file} (first use)", file=sys.stderr)
    data = fetch_bytes(HF.format(repo=repo, file=file), timeout=180)
    if hashlib.sha256(data).hexdigest() != sha:
        raise RuntimeError(f"{repo}/{file}: checksum mismatch, not used")
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(f".{os.getpid()}.part")
    tmp.write_bytes(data)
    tmp.replace(dst)
    return dst


def charset(yml: str) -> list[str]:
    """The character list of an inference.yml, without a YAML dependency. CTC index 0 is the blank; a space is appended last."""
    out, inside = [], False
    for line in yml.split("\n"):
        if line.strip() == "character_dict:":
            inside = True
            continue
        if not inside:
            continue
        if not line.startswith("  - "):
            break
        v = line[4:]
        if len(v) >= 2 and v[0] == v[-1] == "'":
            v = v[1:-1].replace("''", "'")
        elif len(v) >= 2 and v[0] == v[-1] == '"':
            v = v[1:-1]
            v = {"\\\\": "\\", '\\"': '"'}.get(v) or (chr(int(v[2:], 16)) if re.fullmatch(r"\\[xuU][0-9a-fA-F]+", v) else v)
        out.append(v)
    return ["", *out, " "]


def _session(path: Path):
    import onnxruntime as ort
    so = ort.SessionOptions()
    so.log_severity_level = 3
    so.add_session_config_entry("session.intra_op.allow_spinning", "0")   # eleven models: idle threads must not hold the CPU
    return ort.InferenceSession(str(path), so, providers=["CPUExecutionProvider"])


def pred_reverse(text: str) -> str:
    """The Arabic model reads in visual order: restore reading order, keeping runs of Latin letters and digits left to right."""
    runs = re.findall(r"[a-zA-Z0-9 :*./%+\-]+|[^a-zA-Z0-9 :*./%+\-]", text)
    return "".join(reversed(runs))


def own_share(key: str, text: str) -> tuple[int, float]:
    """Letters of the model's own script in its reading, and their share of all letters."""
    rx = OWN[key]
    own = len(rx.findall(text))
    return own, own / max(1, sum(ch.isalpha() or bool(rx.match(ch)) for ch in text))


def scene_scripts(lines: list[dict[str, tuple[str, float]]]) -> set[str]:
    """Scripts surely present in the photo: some line reads as four or more letters of that script with high confidence."""
    out = set()
    for readings in lines:
        for key in OWN:
            text, conf = readings.get(key, ("", 0.0))
            own, share = own_share(key, text)
            if conf >= 0.9 and own >= 4 and share >= 0.6 and pick(readings)[2] == key:
                out.add(key)
    return out


def pick(readings: dict[str, tuple[str, float]], scene: set[str] = frozenset()) -> tuple[str, float, str]:
    """(text, conf, model) for one line. A script model wins only with enough confident letters of its own script, because every
    model reads something into a foreign script. `scene` names scripts already proven elsewhere in the photo: there a sign that
    looks half Latin ("Kcepokc" for Ксерокс, "ITAOMEYI" for ΣΤΑΘΜΕΥΣ) is read in that script even when the Latin models are a bit
    surer, because they are sure of look-alike letters. The accented-Latin model wins over the default one when it is about as sure."""
    best, margin = None, 0.02
    for key in OWN:
        if key not in readings:
            continue
        if key not in scene and LOOKALIKE.get(key) in scene:
            continue                    # Greek and Cyrillic capitals are look-alikes: the one already proven in the photo stands
        text, conf = readings[key]
        own, share = own_share(key, text)
        if key in scene and own >= 3 and share >= 0.6 and conf >= 0.7 and (best is None or conf > best[1]):
            best, margin = (text, conf, key), 0.2
        elif own >= OWN_MIN_CHARS and share >= OWN_MIN_SHARE and conf >= OWN_MIN_CONF and (best is None or conf > best[1]):
            best, margin = (text, conf, key), 0.02
    base = (*readings.get(MAIN, ("", 0.0)), MAIN)
    if "latin" in readings:
        text, conf = readings["latin"]
        cjk = re.search(r"[぀-ヿ一-鿿]", base[0])
        if text and conf >= base[1] - 0.03 and not (cjk and base[1] >= 0.6):
            base = (text, conf, "latin")
    if best and best[1] >= base[1] - (margin if base[1] < SURE else 0.02):
        return best
    return base


class PPOCRv5:
    name = "ppocrv5"

    def __init__(self, langs: list[str]):
        import cv2  # noqa: F401
        import pyclipper  # noqa: F401
        want = {MAIN, "latin", *(LANG_MODEL[x] for x in langs if x in LANG_MODEL)}
        self.det = _session(_fetch("det", "inference.onnx", MODELS["det"][1]))
        self.rec, failed = {}, []
        for key in (k for k in MODELS if k in want):
            try:
                self.rec[key] = (_session(_fetch(key, "inference.onnx", MODELS[key][1])),
                                 charset(_fetch(key, "inference.yml", MODELS[key][2]).read_text(encoding="utf-8")))
            except Exception as e:  # noqa: BLE001 - one missing script model must not stop the others
                if key == MAIN:
                    raise
                failed.append(key)
                print(f"OCR model {key} unavailable ({str(e)[:100]})", file=sys.stderr)
        self.scene: set[str] = set()
        self.unsupported = [x for x in langs if x not in MAIN_LANGS and LANG_MODEL.get(x) not in self.rec]

    def new_photo(self) -> None:
        """Forget the scripts seen: they carry over between the passes of one photo, not between photos."""
        self.scene = set()

    # ---- detector (DBNet)
    def boxes(self, bgr) -> list:
        import cv2
        import numpy as np
        import pyclipper
        H, W = bgr.shape[:2]
        s = min(1.0, DET_LONG / max(H, W))
        h, w = (max(32, round(v * s / 32) * 32) for v in (H, W))
        x = cv2.resize(bgr, (w, h)).astype("float32") / 255
        x = (x - np.array([.485, .456, .406], "float32")) / np.array([.229, .224, .225], "float32")
        prob = self.det.run(None, {self.det.get_inputs()[0].name: x.transpose(2, 0, 1)[None]})[0][0, 0]
        cnts, _ = cv2.findContours((prob > 0.3).astype("uint8"), cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        out = []
        for c in cnts[:1000]:
            rect = cv2.minAreaRect(c)
            if min(rect[1]) < 3:
                continue
            quad = cv2.boxPoints(rect)
            x0, y0 = np.floor(quad.min(0)).astype(int).clip(0)
            x1, y1 = np.ceil(quad.max(0)).astype(int)
            mask = np.zeros((y1 - y0 + 1, x1 - x0 + 1), "uint8")
            cv2.fillPoly(mask, [(quad - [x0, y0]).astype("int32")], 1)
            roi = prob[y0:y1 + 1, x0:x1 + 1]
            mask = mask[:roi.shape[0], :roi.shape[1]]
            if not mask.any() or float(roi[mask > 0].mean()) < 0.6:
                continue
            area, per = cv2.contourArea(quad), cv2.arcLength(quad, True)
            pc = pyclipper.PyclipperOffset()
            pc.AddPath((quad * 8).astype("int64").tolist(), pyclipper.JT_ROUND, pyclipper.ET_CLOSEDPOLYGON)
            grown = pc.Execute(area * 1.5 / max(per, 1e-6) * 8)
            if len(grown) != 1:
                continue
            q = cv2.boxPoints(cv2.minAreaRect(np.array(grown[0], "float32") / 8))
            out.append(self._order(q * [W / w, H / h]))
        return out

    @staticmethod
    def _order(q):
        import numpy as np
        q = q[np.argsort(q[:, 0])]
        left, right = q[:2][np.argsort(q[:2, 1])], q[2:][np.argsort(q[2:, 1])]
        return np.array([left[0], right[0], right[1], left[1]], "float32")

    @staticmethod
    def crop(bgr, q):
        import cv2
        import numpy as np
        w = int(round(max(np.linalg.norm(q[0] - q[1]), np.linalg.norm(q[3] - q[2]))))
        h = int(round(max(np.linalg.norm(q[0] - q[3]), np.linalg.norm(q[1] - q[2]))))
        if w < 4 or h < 4:
            return None
        m = cv2.getPerspectiveTransform(q, np.array([[0, 0], [w, 0], [w, h], [0, h]], "float32"))
        c = cv2.warpPerspective(bgr, m, (w, h), borderMode=cv2.BORDER_REPLICATE, flags=cv2.INTER_CUBIC)
        return np.rot90(c) if h >= 1.5 * w else c          # a vertical line of text, as PaddleOCR reads it

    # ---- recognizers (CTC)
    def read(self, key: str, crops: list) -> list[tuple[str, float]]:
        import cv2
        import numpy as np
        sess, chars = self.rec[key]
        out: list = [("", 0.0)] * len(crops)
        order = sorted(range(len(crops)), key=lambda i: crops[i].shape[1] / crops[i].shape[0])
        for at in range(0, len(order), 8):
            idx = order[at:at + 8]
            ratio = max(crops[i].shape[1] / crops[i].shape[0] for i in idx)
            W = min(REC_MAX_W, max(320, math.ceil(REC_H * ratio)))
            x = np.zeros((len(idx), 3, REC_H, W), "float32")
            for n, i in enumerate(idx):
                c = crops[i]
                w = min(W, math.ceil(REC_H * c.shape[1] / c.shape[0]))
                x[n, :, :, :w] = (cv2.resize(np.ascontiguousarray(c), (w, REC_H)).astype("float32").transpose(2, 0, 1) / 255 - .5) / .5
            p = sess.run(None, {sess.get_inputs()[0].name: x})[0]
            ids, probs = p.argmax(2), p.max(2)
            for n, i in enumerate(idx):
                keep = (ids[n] != 0) & np.concatenate([[True], ids[n][1:] != ids[n][:-1]])
                k = ids[n][keep]
                text = "".join(chars[j] for j in k if j < len(chars))
                out[i] = (pred_reverse(text) if key == "arabic" else text, float(probs[n][keep].mean()) if len(k) else 0.0)
        return out

    def run(self, im) -> list[dict]:
        import numpy as np
        bgr = np.array(im.convert("RGB"))[:, :, ::-1].copy()
        quads, crops = [], []
        for q in self.boxes(bgr):
            c = self.crop(bgr, q)
            if c is not None:
                quads.append(q)
                crops.append(c)
        if not crops:
            return []
        read = {k: self.read(k, crops) for k in self.rec if k not in OWN}
        def settled(i):
            text, conf = max((read[k][i] for k in read), key=lambda t: t[1])
            return conf >= SURE and sum(ch.isalpha() for ch in text) >= 4
        ask = [i for i in range(len(crops)) if not settled(i)]
        for k in (k for k in self.rec if k in OWN):
            got = self.read(k, [crops[i] for i in ask]) if ask else []
            read[k] = dict(zip(ask, got))
        lines = [{k: read[k][i] for k in read if k not in OWN or i in read[k]} for i in range(len(crops))]
        self.scene |= scene_scripts(lines)
        out = []
        for q, line in zip(quads, lines):
            text, conf, model = pick(line, self.scene)
            if text.strip():
                out.append({"text": text.strip(), "conf": round(conf, 3), "model": model,
                            "box": [max(0, int(q[:, 0].min())), max(0, int(q[:, 1].min())), int(q[:, 0].max()), int(q[:, 1].max())]})
        return out
