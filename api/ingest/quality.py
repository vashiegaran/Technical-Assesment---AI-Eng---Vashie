import hashlib


class DocumentQualityError(ValueError):
    pass


def validate_and_hash(text: str) -> str:
    if not text.strip():
        raise DocumentQualityError("No extractable text")
    if len(text) < 200 or len(text.split()) < 50:
        raise DocumentQualityError("Content too short")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()