import re
import unicodedata


_BOILERPLATE = re.compile(
    r"(?:subscribe|sign up|share this|follow us|cookie|all rights reserved|"
    r"advertisement|read more|related articles)",
    re.IGNORECASE,
)


def clean_text(text: str, *, is_pdf: bool = False) -> str:
    text = unicodedata.normalize("NFKC", text).replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(
        character for character in text
        if character in "\n\t" or unicodedata.category(character) not in {"Cc", "Cs"}
    )
    if is_pdf:
        text = re.sub(r"-\n(?=\S)", "", text)
    lines = []
    for line in text.split("\n"):
        line = re.sub(r"[^\S\n]+", " ", line).strip()
        if _BOILERPLATE.search(line) or (is_pdf and line.isdecimal()):
            continue
        lines.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()