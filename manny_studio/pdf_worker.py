"""Process a bounded PDF selection in a disposable subprocess."""

import json
import sys
from pathlib import Path

from pypdf import PdfReader, PdfWriter

MAX_EXCERPT = 3500


def main():
    source, manifest, first, last, output = sys.argv[1:]
    reader = PdfReader(source, strict=False)
    if reader.is_encrypted:
        raise ValueError("Encrypted PDFs are unsupported.")
    info = {"count": len(reader.pages)}
    start, end = int(first), int(last)
    if start:
        writer = PdfWriter()
        pages = []
        for number in range(start, end + 1):
            page = reader.pages[number - 1]
            try:
                text = (page.extract_text() or "").strip()[:MAX_EXCERPT] if not manifest.endswith("preview.json") else ""
            except (ValueError, TypeError, KeyError):
                text = ""
            resources = page.get("/Resources")
            resources = resources.get_object() if resources else {}
            visual = any(key in resources for key in ("/XObject", "/Shading", "/Pattern"))
            pages.append({"page": number, "text": text, "visual": visual})
            writer.add_page(page, excluded_keys=("/Annots", "/AA", "/AF", "/Metadata", "/PieceInfo"))
        if output:
            writer.write(output)
        info["pages"] = pages
    Path(manifest).write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
