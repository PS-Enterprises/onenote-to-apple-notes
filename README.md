# OneNote → Apple Notes Importer

Converts OneNote notebooks exported as PDF into Apple Notes via the ENEX import format. Handles handwritten notes, renders each page as an image, runs OCR to make handwriting searchable, and preserves the original note creation dates.

## Requirements

- macOS 14.2 (Sonoma) or later
- Python 3.8+
- Dependencies: `pip install -r requirements.txt`

## Exporting from OneNote

### Single section
On any platform: **File → Export → Export as PDF**

### Full notebook (multiple sections)
OneNote for Windows supports exporting an entire notebook. Export each section as a separate PDF and place all PDFs in one folder.

> OneNote for Mac does not support full notebook PDF export — use Windows if you need to export multiple sections at once.

## Usage

### Single section
```bash
python3 pdf_to_apple_notes.py /path/to/Section.pdf
```

### Full notebook (directory of PDFs)
```bash
python3 pdf_to_apple_notes.py /path/to/sections/
```
Each PDF becomes a separate `.enex` file in `~/Downloads/enex/`.

### Options
```
--out        Output .enex file (single PDF) or directory (multiple PDFs)
--dry-run    Preview detected notes without generating output
--no-ocr     Skip OCR (faster, handwriting won't be searchable)
--dpi        Render resolution, default 150
--count N    Generate only the first N notes (for testing)
--start N    Skip the first N-1 notes (for resuming after a failure)
```

## Importing into Apple Notes

1. Open **Apple Notes**
2. **File → Import Notes…**
3. Select the generated `.enex` file
4. When importing a full notebook, import each section's `.enex` separately and choose a destination folder matching the section name — this recreates your notebook structure

## How it works

1. Parses the PDF to detect note boundaries using the date/time header OneNote prints on the first page of each note
2. Renders each page as a JPEG using PyMuPDF
3. Runs OCR via the macOS Vision framework (same engine as Live Text)
4. Writes a `.enex` (Evernote Export XML) file with images embedded as base64 and OCR text included in the note body
5. Apple Notes imports `.enex` natively, embedding images and honoring the `<created>` date for each note

## License

MIT
