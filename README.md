<img src="docs/logo.png" width="72" align="right" alt="">

# Document to Text: PDF, Word, Images (OCR)

Give it links to documents. It downloads each one and returns its text, ready to search, index or feed to an AI model: plain text, clean Markdown with the headings, lists and tables kept, the title, author and dates, the page count and a word count.

Scanned PDFs and photos of paper are read with OCR (Tesseract) in 38 languages. Pages that already carry text are read directly, so OCR runs only where it's needed.

**Don't want to run code or install OCR?** Use the hosted version on [Apify](https://apify.com/dryrunstudio/document-to-text-ocr): paste your links, press Start, read the results through the API. You pay $2 per 1,000 documents read plus $5 per 1,000 pages that need OCR on Apify's free plan, less on paid plans. Links it can't read cost nothing.

![A result row: title, author, page count and word count](docs/screenshot.png)

## What it reads

| Format | How |
| --- | --- |
| PDF | Text layer read directly, with headings, lists and paragraphs rebuilt. Pages without text (scans) go through OCR |
| Scanned PDF | OCR at 300 dpi, page by page |
| Images: PNG, JPEG, TIFF (multi-page), BMP, GIF, WEBP | OCR |
| Word (.docx) | Headings, lists, tables, title and author |
| PowerPoint (.pptx) | One section per slide, with its title, text, tables and speaker notes |
| Excel (.xlsx) | One table per sheet |
| EPUB | Chapters in reading order |
| Web pages (HTML) | The main content, without menus, footers and cookie banners |
| CSV, TSV, plain text | As they are, with the encoding detected |

Old Office files (.doc, .xls, .ppt), OpenDocument, RTF, HEIC and archives get an `unsupported-format` row that says what the file is and how to save it so it can be read.

## What you get back

One row per link (made-up example):

```json
{
  "input": "https://example.com/files/annual-report.pdf",
  "status": "read",
  "fileName": "annual-report.pdf",
  "format": "pdf",
  "title": "Annual Report 2025",
  "author": "Example Corp",
  "createdAt": "2026-03-02T09:14:00",
  "pageCount": 24,
  "pagesRead": 24,
  "ocrPages": 2,
  "ocrConfidence": 93.4,
  "wordCount": 9120,
  "text": "Annual Report 2025\n\nA year of growth ...",
  "markdown": "# Annual Report 2025\n\nA year of growth ...",
  "pages": null,
  "truncated": false,
  "documentKey": "3f1c0d9a8b7e6f51",
  "note": "2 pages were read with OCR (eng)."
}
```

`pages` holds one entry per page (number, text, whether it was OCR'd, OCR confidence) when `includePages` is on.

| `status` | Meaning |
| --- | --- |
| `read` | Text was found and returned |
| `no-text` | The file opened but holds no readable text (for example a scan with OCR off) |
| `unsupported-format` | A format it can't read; the note says what to save it as |
| `too-large` | Bigger than your file size limit |
| `password-protected` | The PDF needs a password |
| `damaged-file` | The file is broken or not what its name says |
| `robots-disallowed` | The site's robots.txt asks robots not to read it |
| `blocked` | The site refused automated visitors |
| `not-found` | Nothing at that address (404) |
| `http-error` | Another error from the site |
| `unreachable` | No connection, timeout or certificate problem |
| `not-a-web-address` | The line isn't an http or https link |
| `error` | Something unexpected; the note says what |

On Apify, only `read` rows are charged, plus the pages that needed OCR.

## Input

```json
{
  "documents": ["https://www.w3.org/WAI/ER/tests/xhtml/testfiles/resources/pdf/dummy.pdf"],
  "ocrMode": "auto",
  "ocrLanguages": ["eng"]
}
```

| Setting | Default | What it does |
| --- | --- | --- |
| `documents` | required | Public http or https links, one per document |
| `ocrMode` | `auto` | `auto`: OCR only pages and images without a text layer. `always`: every page, for PDFs whose text layer is broken. `off` |
| `ocrLanguages` | `["eng"]` | Tesseract language codes. Pick only the ones you need: each extra language makes OCR slower and a little less sure |
| `includeText` | true | The `text` field |
| `includeMarkdown` | true | The `markdown` field |
| `includePages` | false | Text page by page |
| `maxPagesPerDocument` | 500 | Page cap per document |
| `maxFileSizeMb` | 50 | File size cap |
| `respectRobotsTxt` | true | Follow robots.txt, including crawl delays |
| `maxConcurrency` | 4 | Downloads at the same time |

## Good to know

- OCR quality depends on the scan. Clean typed pages usually come back near word-perfect; handwriting, stamps, faint copies and photos at an angle do worse. `ocrConfidence` (0 to 100) says how sure the engine was.
- Tables in PDFs come back as text in reading order, not as Markdown tables. Tables in Word, PowerPoint, Excel, EPUB and web pages keep their rows and columns.
- Images inside Word or PowerPoint files aren't OCR'd.
- A row holds about 8 MB of text. Longer documents are cut, with `truncated: true` and a note.
- Dates are given as the file stores them, without a time zone.

## How it behaves on other people's sites

- It introduces itself as `DryRunDocumentReader` and links back to its page.
- It obeys robots.txt by default, including crawl delays, and waits between requests to the same site.
- It opens only the links you give it. It doesn't crawl.
- Nothing is sent to any outside service: downloads and OCR happen where the tool runs.

## Run it yourself

It's built and tested on Python 3.13.

```bash
git clone https://github.com/dryrunstudio/document-to-text-ocr
cd document-to-text-ocr
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

For OCR, install Tesseract and the languages you need, and make sure `tesseract` is on your PATH:

- Debian or Ubuntu: `sudo apt install tesseract-ocr tesseract-ocr-eng` (add `tesseract-ocr-deu`, `tesseract-ocr-fra` and so on)
- macOS: `brew install tesseract tesseract-lang`
- Windows: the installer from the [Tesseract project](https://github.com/tesseract-ocr/tesseract#installing-tesseract)

Without Tesseract, files with a text layer are still read; scans and images give no text, and the log says so. The `Dockerfile` installs Tesseract with all 38 languages.

Write your input to `storage/key_value_stores/default/INPUT.json`, for example `{"documents": ["https://www.w3.org/WAI/ER/tests/xhtml/testfiles/resources/pdf/dummy.pdf"]}`, then run:

```bash
python -m docs_to_text
```

The results are written to `storage/datasets/default/`, one JSON file per document. Locally the tool logs that it ignores charge events; that only matters on Apify. With the [Apify CLI](https://docs.apify.com/cli) you can also use `apify run --input '{...}'`.

Tests: `pip install -r requirements-dev.txt`, then `pytest`.

## License

The source is available under the [PolyForm Noncommercial License 1.0.0](LICENSE.md): free for personal, research, educational and non-profit use. For business use, run the [hosted version on Apify](https://apify.com/dryrunstudio/document-to-text-ocr).

## More from Dry Run Studio

- [Company Website Contact Finder](https://github.com/dryrunstudio/company-website-contact-finder): the public email, phone number and social profiles for each website on a list. [Hosted on Apify](https://apify.com/dryrunstudio/company-website-contact-finder).
- [Company Careers Job Finder](https://github.com/dryrunstudio/company-careers-job-finder): every open job at each company on a list, read from its own job board. [Hosted on Apify](https://apify.com/dryrunstudio/company-careers-job-finder).
