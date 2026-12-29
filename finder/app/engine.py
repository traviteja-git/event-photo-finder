"""Two ways to turn a face into numbers.

immich  (default)  Immich's buffalo_l model. Accurate, but licensed for non-commercial research only.
opencv             OpenCV's YuNet (MIT) and SFace (Apache-2.0). Use this if money is involved.
"""

import hashlib
import io
import json
import os
import threading

import httpx
import numpy as np

from . import store

NAME = os.getenv("FACE_ENGINE") or "immich"
ML_URL = os.getenv("ML_URL", "http://immich-machine-learning:3003")
MODEL = os.getenv("FACE_MODEL", "buffalo_l")  # must match Immich's facial recognition model
HUB = "https://huggingface.co/opencv"
FILES = {  # name: (repository, checksum)
    "face_detection_yunet_2023mar.onnx": (
        "face_detection_yunet", "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    "face_recognition_sface_2021dec.onnx": (
        "face_recognition_sface", "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"),
}
_models = None
_lock = threading.Lock()  # OpenCV models are not safe to share between threads


class Unavailable(Exception):
    """The model is not ready. Try again later."""


class BadImage(Exception):
    """This picture cannot be read."""


def default_distance() -> float:
    return 0.637 if NAME == "opencv" else 0.5


def faces(image: bytes) -> list[tuple[list[float], float]]:
    """Every face in the picture as (embedding, share of the picture it covers)."""
    return _opencv(image) if NAME == "opencv" else _immich(image)


def _immich(image: bytes) -> list:
    entries = {
        "facial-recognition": {
            "detection": {"modelName": MODEL, "options": {"minScore": 0.7}},
            "recognition": {"modelName": MODEL},
        }
    }
    try:
        res = httpx.post(f"{ML_URL}/predict", data={"entries": json.dumps(entries)},
                         files={"image": ("picture.jpg", image)}, timeout=300)  # first call downloads the model
    except httpx.HTTPError as err:
        raise Unavailable("Face search is still starting. Please try again in a minute.") from err
    if res.status_code >= 500:
        raise Unavailable("Face search is not ready yet. Please try again in a few minutes.")
    if res.status_code >= 400:
        raise BadImage
    data = res.json()
    area = max(data.get("imageWidth", 0) * data.get("imageHeight", 0), 1)
    out = []
    for f in data.get("facial-recognition", []):
        box = f.get("boundingBox", {})
        size = (box.get("x2", 0) - box.get("x1", 0)) * (box.get("y2", 0) - box.get("y1", 0)) / area
        emb = f["embedding"]
        out.append((json.loads(emb) if isinstance(emb, str) else emb, size))
    return out


def model_file(name: str) -> str:
    """Download a model once and check it is the file we expect."""
    repo, digest = FILES[name]
    target = store.STATE_DIR / "models" / name
    if not target.exists():
        target.parent.mkdir(exist_ok=True)
        try:
            res = httpx.get(f"{HUB}/{repo}/resolve/main/{name}", follow_redirects=True, timeout=600)
            res.raise_for_status()
        except httpx.HTTPError as err:
            raise Unavailable("Face search is still starting. Please try again in a minute.") from err
        if hashlib.sha256(res.content).hexdigest() != digest:
            raise Unavailable("The face model download did not match. Please tell the host.")
        part = target.with_suffix(f".{os.getpid()}.part")
        part.write_bytes(res.content)
        part.replace(target)
    return str(target)


def _opencv(image: bytes) -> list:
    global _models
    import cv2
    from PIL import Image, ImageOps

    try:
        picture = ImageOps.exif_transpose(Image.open(io.BytesIO(image))).convert("RGB")
        picture.thumbnail((1600, 1600))
    except Exception as err:
        raise BadImage from err
    pixels = np.asarray(picture)[:, :, ::-1].copy()  # OpenCV wants blue first
    height, width = pixels.shape[:2]
    with _lock:
        if _models is None:
            detector, recognizer = (model_file(n) for n in FILES)
            _models = (cv2.FaceDetectorYN.create(detector, "", (320, 320), 0.8),
                       cv2.FaceRecognizerSF.create(recognizer, ""))
        detector, recognizer = _models
        detector.setInputSize((width, height))
        found = detector.detect(pixels)[1]
        out = []
        for row in found if found is not None else []:
            emb = recognizer.feature(recognizer.alignCrop(pixels, row))[0]
            out.append((emb.tolist(), float(row[2] * row[3]) / (width * height)))
    return out
