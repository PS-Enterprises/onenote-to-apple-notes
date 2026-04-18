#!/usr/bin/env python3
"""
PDF → Apple Notes Importer via ENEX format (for OneNote handwritten exports)
=============================================================================
Single PDF (one section):
  python3 pdf_to_apple_notes.py /path/to/Section.pdf
  python3 pdf_to_apple_notes.py /path/to/Section.pdf --dry-run
  python3 pdf_to_apple_notes.py /path/to/Section.pdf --no-ocr
  python3 pdf_to_apple_notes.py /path/to/Section.pdf --count 2 --out /tmp/test.enex

Directory of PDFs (full notebook, one PDF per section):
  python3 pdf_to_apple_notes.py /path/to/sections/
  python3 pdf_to_apple_notes.py /path/to/sections/ --out ~/Downloads/enex/

  Each PDF becomes a separate .enex file named after the PDF.
  Import each .enex into Apple Notes via File → Import Notes, choosing a
  destination folder per section to preserve the notebook structure.

OPTIONS:
  --out       Output path: .enex file (single PDF) or directory (multiple PDFs)
              Defaults: ~/Downloads/onenote_import.enex or ~/Downloads/enex/
  --dry-run   Preview note list without generating output
  --no-ocr    Skip OCR (faster, but handwriting won't be searchable)
  --dpi       Render resolution (default: 150)
  --start     Start at note N (1-based, for resuming within a section)
  --count     Generate at most N notes (for testing)
"""

import argparse
import base64
import hashlib
import html
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

try:
    import fitz  # pymupdf
except ImportError:
    print("Installing pymupdf...")
    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "pymupdf"],
                   check=True)
    import fitz


DATE_PATTERN = re.compile(
    r'\b(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),'
    r'\s+(\w+ \d+,\s+\d{4}\s+\d+:\d+\s+[AP]M)',
    re.IGNORECASE
)
DATE_FORMAT = "%B %d, %Y %I:%M %p"


# ---------------------------------------------------------------------------
# OCR via macOS Vision framework
# ---------------------------------------------------------------------------

def check_ocr_available():
    try:
        import Vision   # noqa: F401
        import Quartz   # noqa: F401
        return True
    except ImportError:
        return False


def install_ocr_deps():
    print("  Installing OCR dependencies (pyobjc-framework-Vision)...")
    result = subprocess.run(
        [sys.executable, "-m", "pip", "install", "--quiet",
         "pyobjc-framework-Vision", "pyobjc-framework-Quartz"],
        capture_output=True, text=True,
    )
    return result.returncode == 0


def ocr_image_file(file_path):
    """Run macOS Vision OCR on an image file. Returns recognized text."""
    import Vision
    import Quartz

    with open(file_path, "rb") as f:
        image_data = f.read()

    data_provider = Quartz.CGDataProviderCreateWithCFData(image_data)
    cg_image = Quartz.CGImageCreateWithJPEGDataProvider(
        data_provider, None, True, Quartz.kCGRenderingIntentDefault
    )
    if cg_image is None:
        cg_image = Quartz.CGImageCreateWithPNGDataProvider(
            data_provider, None, True, Quartz.kCGRenderingIntentDefault
        )
    if cg_image is None:
        return ""

    request = Vision.VNRecognizeTextRequest.alloc().init()
    request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    request.setAutomaticallyDetectsLanguage_(True)

    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(
        cg_image, None
    )
    success = handler.performRequests_error_([request], None)
    if not success[0]:
        return ""

    results = request.results()
    if not results:
        return ""

    lines = []
    for obs in results:
        candidate = obs.topCandidates_(1)
        if candidate:
            lines.append(candidate[0].string())
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# PDF parsing
# ---------------------------------------------------------------------------

def extract_page_header(page, fraction=0.15):
    blocks = page.get_text("blocks")
    threshold = page.rect.height * fraction
    top_blocks = [b for b in blocks if b[1] < threshold]
    return " | ".join(b[4].strip().replace("\n", " ") for b in top_blocks if b[4].strip())


def parse_header(header_text):
    """Return (title, datetime) from a OneNote page header, or (None, None)."""
    m = DATE_PATTERN.search(header_text)
    if not m:
        return None, None
    date_str = m.group(2).strip()
    try:
        dt = datetime.strptime(date_str, DATE_FORMAT)
    except ValueError:
        dt = None
    before_date = header_text[:m.start()].strip(" |")
    parts = [p.strip() for p in before_date.split("|") if p.strip()]
    title = parts[-1] if parts else before_date
    return title, dt


def detect_note_boundaries(doc):
    notes = []
    for i in range(doc.page_count):
        header = extract_page_header(doc[i])
        title, dt = parse_header(header)
        if title is not None:
            notes.append({"title": title, "date": dt, "pages": [i]})
        elif notes:
            notes[-1]["pages"].append(i)
    return notes


def render_page_to_file(page, path, dpi=150, quality=85):
    """Render a PDF page to a JPEG file at the given path."""
    mat = fitz.Matrix(dpi / 72, dpi / 72)
    pix = page.get_pixmap(matrix=mat, alpha=False)
    pix.save(path, jpg_quality=quality)
    return os.path.getsize(path)


# ---------------------------------------------------------------------------
# ENEX generation
# ---------------------------------------------------------------------------

def make_enex_note(title, dt, page_images):
    """
    Build an ENEX <note> XML string.
    page_images: list of (jpeg_bytes, ocr_text) tuples
    """
    created = dt.strftime("%Y%m%dT%H%M%SZ") if dt else ""

    media_tags = []
    for jpeg_bytes, _ in page_images:
        md5 = hashlib.md5(jpeg_bytes).hexdigest()
        media_tags.append(f'<en-media type="image/jpeg" hash="{md5}"/>')

    ocr_divs = []
    for _, text in page_images:
        if text and text.strip():
            escaped = html.escape(text).replace("\n", "<br/>")
            ocr_divs.append(f'<div style="font-size:12px;color:#666;">{escaped}</div>')

    content_inner = "\n".join(media_tags)
    if ocr_divs:
        content_inner += (
            '\n<div style="font-size:11px;color:#aaa;margin-top:16px;">Recognized handwriting:</div>\n'
            + "\n".join(ocr_divs)
        )

    content_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<!DOCTYPE en-note SYSTEM "http://xml.evernote.com/pub/enml2.dtd">'
        f'<en-note>{content_inner}</en-note>'
    )

    resources = []
    for i, (jpeg_bytes, _) in enumerate(page_images):
        b64 = base64.b64encode(jpeg_bytes).decode()
        resources.append(
            "<resource>"
            f"<data encoding=\"base64\">{b64}</data>"
            "<mime>image/jpeg</mime>"
            "<resource-attributes>"
            f"<file-name>page{i+1}.jpg</file-name>"
            "</resource-attributes>"
            "</resource>"
        )

    parts = ["<note>", f"<title>{html.escape(title)}</title>"]
    if created:
        parts.append(f"<created>{created}</created>")
    parts.append(f"<content><![CDATA[{content_xml}]]></content>")
    parts.extend(resources)
    parts.append("</note>")
    return "\n".join(parts)


def write_enex(notes_xml, out_path):
    export_date = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    doc = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE en-export SYSTEM "http://xml.evernote.com/pub/evernote-export3.dtd">\n'
        f'<en-export export-date="{export_date}" application="Evernote" version="10.0">\n'
        + "\n".join(notes_xml)
        + "\n</en-export>\n"
    )
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(doc)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def process_pdf(pdf_path, out_path, ocr_enabled, args):
    """Process a single PDF and write a .enex file. Returns number of notes written."""
    print(f"\nOpening {pdf_path}...")
    doc = fitz.open(pdf_path)
    notes = detect_note_boundaries(doc)
    print(f"  {doc.page_count} pages, {len(notes)} notes detected")

    if args.dry_run:
        print()
        for i, note in enumerate(notes, 1):
            dt_str = note["date"].strftime("%Y-%m-%d %H:%M") if note["date"] else "unknown date"
            pages_str = (f"p{note['pages'][0]+1}" if len(note['pages']) == 1
                         else f"p{note['pages'][0]+1}–{note['pages'][-1]+1}")
            print(f"  [{i:2d}] {note['title'][:60]:<60}  {dt_str}  ({len(note['pages'])} page(s), {pages_str})")
        print(f"  DRY RUN — {len(notes)} notes would be exported")
        return len(notes)

    notes_to_process = notes[args.start - 1:]
    if args.count is not None:
        notes_to_process = notes_to_process[:args.count]

    notes_xml = []
    with tempfile.TemporaryDirectory() as tmpdir:
        for i, note in enumerate(notes_to_process, 1):
            note_num = i + args.start - 1
            title = note["title"]
            dt = note["date"]
            pages = note["pages"]
            dt_str = dt.strftime("%Y-%m-%d %H:%M") if dt else "unknown"
            print(f"  [{note_num}/{len(notes)}] {title}")
            print(f"           Date:  {dt_str}  |  Pages: {len(pages)}")

            page_images = []
            total_kb = 0
            for j, pg_idx in enumerate(pages):
                img_path = os.path.join(tmpdir, f"note{note_num:03d}_page{j+1:02d}.jpg")
                size = render_page_to_file(doc[pg_idx], img_path, dpi=args.dpi)
                total_kb += size
                with open(img_path, "rb") as f:
                    jpeg_bytes = f.read()
                ocr_text = ocr_image_file(img_path) if ocr_enabled else ""
                page_images.append((jpeg_bytes, ocr_text))

            total_words = sum(len(t.split()) for _, t in page_images)
            print(f"           Rendered: {total_kb // 1024} KB  |  OCR: ~{total_words} words")
            notes_xml.append(make_enex_note(title, dt, page_images))
            print()

    print(f"Writing {len(notes_xml)} notes to {out_path}...")
    write_enex(notes_xml, out_path)
    size_mb = os.path.getsize(out_path) / (1024 * 1024)
    print(f"  Done — {size_mb:.1f} MB")
    return len(notes_xml)


def main():
    parser = argparse.ArgumentParser(
        description="Export OneNote PDF(s) to Apple Notes-compatible .enex file(s)."
    )
    parser.add_argument(
        "input",
        help="Path to a single PDF, or a directory of PDFs (one per section)",
    )
    parser.add_argument(
        "--out",
        default=None,
        help=(
            "Output path. For a single PDF: .enex file "
            "(default: ~/Downloads/onenote_import.enex). "
            "For a directory: output directory "
            "(default: ~/Downloads/enex/)"
        ),
    )
    parser.add_argument("--dry-run", action="store_true",
                        help="Preview without generating output")
    parser.add_argument("--no-ocr", action="store_true",
                        help="Skip OCR (faster, no text search)")
    parser.add_argument("--dpi", type=int, default=150,
                        help="Render DPI (default: 150)")
    parser.add_argument("--start", type=int, default=1,
                        help="Start at note N within a section (1-based, for resuming)")
    parser.add_argument("--count", type=int, default=None,
                        help="Generate at most N notes (for testing)")
    args = parser.parse_args()

    input_path = os.path.expanduser(args.input)

    ocr_enabled = not args.no_ocr
    if ocr_enabled and not args.dry_run:
        if not check_ocr_available():
            if install_ocr_deps():
                ocr_enabled = check_ocr_available()
            else:
                ocr_enabled = False
        print(f"OCR: {'enabled' if ocr_enabled else 'unavailable (install pyobjc-framework-Vision)'}")

    # --- Directory mode: one PDF per section ---
    if os.path.isdir(input_path):
        pdfs = sorted(Path(input_path).glob("*.pdf"))
        if not pdfs:
            print(f"Error: no .pdf files found in '{input_path}'")
            sys.exit(1)

        out_dir = os.path.expanduser(args.out) if args.out else os.path.expanduser("~/Downloads/enex")
        if not args.dry_run:
            os.makedirs(out_dir, exist_ok=True)

        print(f"\nFound {len(pdfs)} PDF(s) in {input_path}")
        print(f"Output directory: {out_dir}\n")

        enex_files = []
        for pdf in pdfs:
            section_name = pdf.stem
            out_path = os.path.join(out_dir, section_name + ".enex")
            print(f"{'='*55}")
            print(f"Section: {section_name}")
            process_pdf(str(pdf), out_path, ocr_enabled, args)
            enex_files.append((section_name, out_path))

        print(f"\n{'='*55}")
        if args.dry_run:
            print("DRY RUN complete.")
        else:
            print("All sections exported. To import into Apple Notes:")
            print()
            for i, (section_name, enex_path) in enumerate(enex_files, 1):
                print(f"  {i}. File → Import Notes… → {enex_path}")
                print(f"     Choose folder: \"{section_name}\"")
            print()
            print("Importing each .enex separately lets you route each section")
            print("into its own Notes folder, preserving your notebook structure.")
        print(f"{'='*55}")

    # --- Single PDF mode ---
    elif os.path.isfile(input_path):
        out_path = os.path.expanduser(args.out) if args.out else \
                   os.path.expanduser("~/Downloads/onenote_import.enex")
        process_pdf(input_path, out_path, ocr_enabled, args)

        if not args.dry_run:
            print()
            print("=" * 55)
            print("To import into Apple Notes:")
            print("  1. Open Apple Notes")
            print("  2. File → Import Notes…")
            print(f"  3. Select: {out_path}")
            print("  4. Notes will create an 'Imported Notes' folder")
            print("=" * 55)
    else:
        print(f"Error: '{input_path}' is not a file or directory")
        sys.exit(1)


if __name__ == "__main__":
    main()
