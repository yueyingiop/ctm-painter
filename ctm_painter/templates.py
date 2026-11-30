"""Portable texture templates stored separately from project files."""
from __future__ import annotations

import io
import json
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from .project import atomic_write, decode_image, png_bytes


@dataclass
class TextureTemplate:
    name: str
    image: Image.Image
    uid: str = ""
    source: str = "layer"

    def __post_init__(self):
        self.uid = self.uid or uuid.uuid4().hex

    def to_bytes(self) -> bytes:
        result = io.BytesIO()
        with zipfile.ZipFile(result, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("template.json", json.dumps({"format": "ctm-template", "version": 1,
                              "name": self.name, "uid": self.uid, "source": self.source}, ensure_ascii=False))
            archive.writestr("texture.png", png_bytes(self.image))
        return result.getvalue()

    @classmethod
    def load(cls, path: Path) -> "TextureTemplate":
        if path.suffix.lower() == ".png":
            return cls(path.stem, decode_image(path.read_bytes()))
        with zipfile.ZipFile(path) as archive:
            if len(archive.infolist()) > 8 or sum(x.file_size for x in archive.infolist()) > 80 * 1024 * 1024:
                raise ValueError("模板过大")
            metadata = json.loads(archive.read("template.json"))
            if metadata.get("format") != "ctm-template" or metadata.get("version") != 1:
                raise ValueError("模板格式无效")
            return cls(str(metadata["name"]), decode_image(archive.read("texture.png")),
                       source=metadata.get("source", "layer"))


class TemplateLibrary:
    def __init__(self, directory: Path):
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)

    def items(self) -> list[TextureTemplate]:
        result = []
        for path in sorted(self.directory.glob("*.ctmtmpl"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                template = TextureTemplate.load(path)
                template.uid = path.stem
                result.append(template)
            except (OSError, ValueError, KeyError, zipfile.BadZipFile, json.JSONDecodeError):
                continue
        return result

    def save(self, template: TextureTemplate):
        # Use application-generated UUIDs as filenames, independently of template titles.
        template.uid = uuid.uuid4().hex
        atomic_write(self.directory / f"{template.uid}.ctmtmpl", template.to_bytes())

    def remove(self, template: TextureTemplate):
        if len(template.uid) != 32 or any(c not in "0123456789abcdef" for c in template.uid):
            raise ValueError("模板编号无效")
        (self.directory / f"{template.uid}.ctmtmpl").unlink(missing_ok=True)
