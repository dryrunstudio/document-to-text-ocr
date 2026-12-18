"""Apify entry point: read the input, download each document, save one row per document with its text."""
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import os
import time
import re
import threading
from decimal import Decimal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from apify import Actor, Event

from . import __version__, ocr
from .net import Net
from .readers import Options, ReadProblem, read, sniff

EVENT = "document"                      # one document with text delivered; its price is set in Apify Console
OCR_EVENT = "ocr-page"                  # one page or image whose text came from OCR, on top of its document
DATASET_ITEM_EVENT = "apify-default-dataset-item"
STATE_KEY = "STATE"
MAX_ROW_BYTES = 8_500_000               # Apify refuses dataset items over about 9 MB
STATUSES = ("read", "no-text", "unsupported-format", "too-large", "password-protected", "damaged-file",
            "robots-disallowed", "blocked", "not-found", "http-error", "unreachable", "not-a-web-address", "error")
FIELDS = ("input", "url", "status", "fileName", "format", "contentType", "fileSizeBytes", "title", "author", "subject",
          "createdAt", "modifiedAt", "pageCount", "pagesRead", "ocrPages", "ocrConfidence", "wordCount",
          "characterCount", "text", "markdown", "pages", "truncated", "documentKey", "note")
ERRORS = {"timeout": ("unreachable", "The server did not answer in time."),
          "no connection": ("unreachable", "The server could not be reached (no connection or no such address)."),
          "certificate problem": ("unreachable", "The server's security certificate is not valid."),
          "too many redirects": ("unreachable", "The address redirects in a loop.")}


def site_key(text: str) -> str:
    """Two spellings of one address share a key: the scheme, a leading "www.", the host's case and a trailing slash
    are ignored; the rest of the address keeps its case (file names on servers often depend on it)."""
    text = re.sub(r"^https?://", "", str(text).strip(), flags=re.I)
    text = re.sub(r"^www\.", "", text, flags=re.I)
    host, slash, rest = text.partition("/")
    return (host.lower() + slash + rest).rstrip("/")


def clean_inputs(raw) -> tuple[list[str], int]:
    """One entry per document, in the order given. Returns the list and how many repeats were dropped."""
    seen, out, repeats = set(), [], 0
    for entry in ([raw] if isinstance(raw, str) else raw or []):
        if isinstance(entry, dict):
            entry = entry.get("url") or entry.get("link") or ""
        for line in re.split(r"[\r\n]+", str(entry or "")):
            line = line.strip().strip("\"'<>")
            if not line:
                continue
            for word in line.split() if " " in line and all("." in w for w in line.split()) else [line]:
                key = site_key(word)
                if key in seen:
                    repeats += 1
                    continue
                seen.add(key)
                out.append(word)
    return out, repeats


def to_url(text: str) -> str | None:
    """A full http(s) address for what the buyer typed, or None when it is not one. Dropbox share links are
    switched to their download form."""
    text = text.strip()
    if re.match(r"^[a-z][a-z0-9+.\-]*://", text, re.I):
        if not text.lower().startswith(("http://", "https://")):
            return None
    elif re.match(r"^[\w\-.]+\.[a-z]{2,}(/|$|:\d)", text, re.I):
        text = "https://" + text
    else:
        return None
    parts = urlsplit(text)
    if not parts.netloc or " " in parts.netloc:
        return None
    if parts.netloc.lower().endswith("dropbox.com"):
        query = dict(parse_qsl(parts.query))
        query["dl"] = "1"
        text = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
    return text


def _number(value, default: int, low: int, high: int) -> int:
    try:
        return min(high, max(low, int(value)))
    except (TypeError, ValueError):
        return default


def base_row(raw: str, status: str, note: str = "", url: str = "") -> dict:
    row = {name: None for name in FIELDS}
    row.update({"input": raw, "status": status, "url": url or None, "note": note or None, "pages": [],
                "truncated": False})
    return row


def fit_row(row: dict) -> dict:
    """Keep a row under Apify's item size: the page list goes first, then text and Markdown are shortened."""
    size = len(json.dumps(row, ensure_ascii=False).encode("utf-8"))
    if size <= MAX_ROW_BYTES:
        return row
    notes = [row["note"]] if row["note"] else []
    if row["pages"]:
        row["pages"] = []
        notes.append("The page-by-page text was left out because the document is very large.")
        size = len(json.dumps(row, ensure_ascii=False).encode("utf-8"))
    if size > MAX_ROW_BYTES:
        names = [name for name in ("markdown", "text") if row[name]]
        for _ in range(8):
            size = len(json.dumps(row, ensure_ascii=False).encode("utf-8"))
            if size <= MAX_ROW_BYTES:
                break
            share = (MAX_ROW_BYTES - 20_000) / size              # what part of each long field can stay
            for name in names:
                value = row[name].encode("utf-8")
                row[name] = value[:int(len(value) * share)].decode("utf-8", "ignore")
        row["truncated"] = True
        notes.append("The text was cut short to fit Apify's limit of about 9 MB per row.")
    row["note"] = " ".join(notes) or None
    return row


def document_row(raw: str, download, kind: str, document, options: Options, include_text: bool,
                 include_markdown: bool, include_pages: bool) -> dict:
    text = document.text
    row = base_row(raw, "read", "", download.url)
    ocr_pages = document.ocr_pages
    confidences = [page.confidence for page in ocr_pages if page.confidence is not None]
    row.update({
        "fileName": download.file_name or None, "format": kind, "contentType": download.content_type or None,
        "fileSizeBytes": len(download.body), "title": document.title, "author": document.author,
        "subject": document.subject, "createdAt": document.created, "modifiedAt": document.modified,
        "pageCount": document.page_count if document.paged else None,
        "pagesRead": len(document.pages) if document.paged else None,
        "ocrPages": len(ocr_pages), "ocrConfidence": round(sum(confidences) / len(confidences), 1) if confidences else None,
        "wordCount": len(text.split()), "characterCount": len(text),
        "text": text if include_text else None, "markdown": document.markdown if include_markdown else None,
        "pages": [{"page": page.number, "text": page.text, "ocr": page.ocr} for page in document.pages]
        if include_pages and document.paged else [],
        "documentKey": hashlib.sha1(site_key(raw).encode("utf-8")).hexdigest()[:16],
    })
    notes = list(document.notes)
    if ocr_pages:
        notes.append(f"{len(ocr_pages)} {'page was' if len(ocr_pages) == 1 else 'pages were'} read with OCR "
                     f"({'+'.join(options.languages)}).")
    row["note"] = " ".join(notes) or None
    return fit_row(row)


async def finished_inputs() -> set[str]:
    """The inputs this run already saved a row for. Empty for a new run; filled after a restart."""
    dataset = await Actor.open_dataset()
    done = set()
    async for entry in dataset.iterate_items(fields=["input"]):
        if entry.get("input"):
            done.add(entry["input"])
    return done


async def main() -> None:
    async with Actor:
        actor_input = await Actor.get_input() or {}
        documents, repeats = clean_inputs(actor_input.get("documents"))
        if not documents:
            await Actor.fail(status_message="No documents given. Add at least one link to a PDF, Word, PowerPoint, "
                                            "Excel, web page or image file.")
            return
        mode = str(actor_input.get("ocrMode") or "auto").lower()
        mode = mode if mode in ("auto", "always", "off") else "auto"
        wanted = [code for code in (actor_input.get("ocrLanguages") or ["eng"]) if code in ocr.LANGUAGES] or ["eng"]
        installed = ocr.installed_languages()
        languages = [code for code in wanted if not installed or code in installed] or ["eng"]
        options = Options(mode, languages, _number(actor_input.get("maxPagesPerDocument"), 500, 1, 10_000))
        include_text = bool(actor_input.get("includeText", True))
        include_markdown = bool(actor_input.get("includeMarkdown", True))
        include_pages = bool(actor_input.get("includePages", False))
        max_bytes = _number(actor_input.get("maxFileSizeMb"), 50, 1, 200) * 1_000_000
        concurrency = _number(actor_input.get("maxConcurrency"), 4, 1, 20)
        cpu_slots = asyncio.Semaphore(max(1, int(os.environ.get("ACTOR_MEMORY_MBYTES") or 1024) // 4096))  # a full core each
        net = Net(respect_robots=bool(actor_input.get("respectRobotsTxt", True)), concurrency=concurrency)
        if mode != "off" and not ocr.tesseract_path():
            Actor.log.warning("The OCR engine is not installed here; scanned pages and images will give no text.")

        state = await Actor.get_value(STATE_KEY) or {}
        finished = set(state.get("finished") or []) | await finished_inputs()
        counts = {"documentsRead": 0, "ocrPages": 0, "notRead": 0, "ocrPagesSkipped": 0, **(state.get("counts") or {})}
        todo = [entry for entry in documents if entry not in finished]
        Actor.log.info("Document to Text %s: %d documents (%d repeats dropped, %d already done). OCR %s, %s.",
                       __version__, len(documents), repeats, len(documents) - len(todo), mode, "+".join(languages))

        async def save_state(_event=None) -> None:
            await Actor.set_value(STATE_KEY, {"finished": sorted(finished), "counts": counts})

        stop, moving = asyncio.Event(), False

        async def on_migrating(_event=None) -> None:
            nonlocal moving
            moving = True
            stop.set()
            await save_state()

        async def on_aborting(_event=None) -> None:
            stop.set()
            await save_state()

        Actor.on(Event.PERSIST_STATE, save_state)
        Actor.on(Event.MIGRATING, on_migrating)
        Actor.on(Event.ABORTING, on_aborting)
        charging = Actor.get_charging_manager()
        paid_row = asyncio.Lock()
        stopped_by_budget = False

        # Money the spending limit still allows is reserved before any work that will be charged: the document
        # price before a document is read, one OCR page's price before each OCR page. So no work is ever done that
        # the limit can't pay for (OCR time is our cost), and documents read side by side can't overspend.
        pricing = charging.get_pricing_info()
        per_event = pricing.per_event_prices if pricing.is_pay_per_event else {}
        document_price = per_event.get(EVENT, Decimal(0)) + per_event.get(DATASET_ITEM_EVENT, Decimal(0))
        ocr_price = per_event.get(OCR_EVENT, Decimal(0))
        budget_lock = threading.Lock()
        reserved = [Decimal(0)]

        def reserve(amount: Decimal) -> bool:
            if not pricing.is_pay_per_event:
                return True
            with budget_lock:
                left = pricing.max_total_charge_usd - charging.calculate_total_charged_amount() - reserved[0]
                if left < amount:
                    return False
                reserved[0] += amount
                return True

        def release(amount: Decimal) -> None:
            if pricing.is_pay_per_event:
                with budget_lock:
                    reserved[0] -= amount

        def affordable() -> bool:
            if reserve(document_price):
                release(document_price)
                return True
            return False

        async def save_free(row: dict) -> None:
            await Actor.push_data(row)
            counts["notRead"] += 1

        async def save_paid(row: dict, held: Decimal) -> bool:
            """Save one paid row and charge its OCR pages, out of the money reserved for it."""
            async with paid_row:
                await Actor.push_data(row, charged_event_name=EVENT)
                finished.add(row["input"])
                counts["documentsRead"] += 1
                if row["ocrPages"]:
                    # Charged after the row is saved: a restart finds the row and never charges these pages again.
                    await charging.charge(OCR_EVENT, count=row["ocrPages"], idempotency_key=f"ocr-{row['documentKey']}")
                    counts["ocrPages"] += row["ocrPages"]
                release(held)                      # after the charges, so the money is never counted as free twice
            return True

        async def handle(raw: str) -> bool:
            nonlocal stopped_by_budget
            url = to_url(raw)
            if url is None:
                await save_free(base_row(raw, "not-a-web-address", "This is not a web address (http or https)."))
                return True
            download = await net.get(url, max_bytes=max_bytes)
            if download.error == "robots":
                await save_free(base_row(raw, "robots-disallowed", "The website's robots.txt asks automated visitors "
                                         "not to read this address, so it was skipped.", download.url))
                return True
            if download.error == "too large":
                await save_free(base_row(raw, "too-large", f"The file is larger than your limit of "
                                         f"{max_bytes // 1_000_000} MB.", download.url))
                return True
            if download.error:
                status, note = ERRORS.get(download.error, ("unreachable", f"The download failed ({download.error})."))
                await save_free(base_row(raw, status, note, download.url))
                return True
            if download.blocked:
                await save_free(base_row(raw, "blocked", f"The website refused automated visitors (HTTP "
                                         f"{download.status}).", download.url))
                return True
            if download.status in (404, 410):
                await save_free(base_row(raw, "not-found", f"There is no file at this address (HTTP {download.status}).",
                                         download.url))
                return True
            if not 200 <= download.status < 300:
                await save_free(base_row(raw, "http-error", f"The server answered HTTP {download.status}.", download.url))
                return True
            kind = sniff(download.body, download.content_type, download.file_name)
            started = time.monotonic()
            if stopped_by_budget or not reserve(document_price):
                stopped_by_budget = True
                return False                       # not read: the limit can't pay for another document
            held = [document_price]

            def allow_ocr_page() -> bool:
                if reserve(ocr_price):
                    held[0] += ocr_price
                    return True
                return False

            try:
                async with cpu_slots:
                    document = await asyncio.to_thread(read, kind, download.body,
                                                       dataclasses.replace(options, ocr_allow=allow_ocr_page),
                                                       download.charset)
            except ReadProblem as problem:
                release(held[0])
                row = base_row(raw, problem.status, problem.note, download.url)
                row.update({"fileName": download.file_name or None, "contentType": download.content_type or None,
                            "fileSizeBytes": len(download.body),
                            "format": None if kind.startswith("unsupported:") else kind})
                await save_free(row)
                return True
            row = document_row(raw, download, kind, document, options, include_text, include_markdown, include_pages)
            Actor.log.info(f"{row['fileName'] or row['input']}: {kind}, {row['pagesRead'] or 1} page(s), "
                           f"{row['ocrPages']} with OCR, {time.monotonic() - started:.1f} s")
            counts["ocrPagesSkipped"] += document.ocr_skipped
            if document.ocr_skipped:
                stopped_by_budget = True           # this document is the last one the limit pays for
            if not any(ch.isalnum() for ch in document.text):
                release(held[0])
                if document.ocr_skipped:
                    return False                   # nothing read before the limit: not finished, no row, no charge
                row.update({"status": "no-text", "text": None, "markdown": None, "pages": [], "ocrPages": 0,
                            "ocrConfidence": None})
                why = "The document holds no readable text."
                if kind in ("pdf", "image") and mode == "off":
                    why += " OCR is off; turn it on to read scanned pages and images."
                row["note"] = " ".join(filter(None, [why, *document.notes])) or None
                await save_free(row)
                return True
            return await save_paid(row, held[0])

        async def worker(queue: asyncio.Queue) -> None:
            while not queue.empty() and not stop.is_set():
                raw = queue.get_nowait()
                try:
                    saved = await handle(raw)
                except Exception as exc:          # one odd document must never stop the whole run
                    Actor.log.exception("Unexpected problem with %s", raw)
                    await save_free(base_row(raw, "error", f"Unexpected problem while reading this document "
                                                           f"({type(exc).__name__})."))
                    saved = True
                if not saved:
                    stop.set()                     # cut off by the spending limit: this document is not finished
                    break
                finished.add(raw)
                if stopped_by_budget:
                    stop.set()                     # the last document was cut short by the limit
                done = counts["documentsRead"] + counts["notRead"]
                if done % 10 == 0:
                    await Actor.set_status_message(f"{len(finished)} of {len(documents)} documents done, "
                                                   f"{counts['documentsRead']} with text")

        try:
            if todo and affordable():
                queue: asyncio.Queue = asyncio.Queue()
                for entry in todo:
                    queue.put_nowait(entry)
                await asyncio.gather(*(worker(queue) for _ in range(min(concurrency, len(todo)))))
            elif todo:
                stopped_by_budget = True
        finally:
            await net.close()
            await save_state()
        if moving and not stopped_by_budget and len(finished) < len(documents):
            Actor.log.info("The run is being moved to another server. It carries on there with the documents left.")
            await Actor.reboot()
            return
        left = len(documents) - len(finished)
        summary = {**counts, "documentsGiven": len(documents), "documentsNotFinished": left, "repeatsDropped": repeats,
                   "ocrMode": mode, "ocrLanguages": languages, "version": __version__}
        await Actor.set_value("SUMMARY", summary)
        word = "document" if counts["documentsRead"] == 1 else "documents"
        message = f"{len(finished)} of {len(documents)} documents done: {counts['documentsRead']} {word} with text"
        message += f", {counts['ocrPages']} pages read with OCR." if counts["ocrPages"] else "."
        if stopped_by_budget:
            message += " Stopped at your spending limit for this run"
            message += f"; {left} {'document is' if left == 1 else 'documents are'} not finished" if left else ""
            skipped = counts["ocrPagesSkipped"]
            message += (f"; {skipped} {'page was' if skipped == 1 else 'pages were'} not read with OCR "
                        f"and not charged." if skipped else ".")
        Actor.log.info(message)
        await Actor.set_status_message(message, is_terminal=True)
