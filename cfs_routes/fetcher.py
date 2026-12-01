"""
PDF discovery and download for CFS Preferred IFR Routes.

URL pattern: {PDF_BASE_URL}CFSPREFERREDIFRROUTES_{MM-DD-YYYY}.PDF
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date

import httpx

from cfs_routes.config import settings
from cfs_routes.parser import Page, Word

logger = logging.getLogger(__name__)


def pdf_url_for_date(effective: date) -> str | None:
    if not settings.pdf_base_url:
        return None
    date_str = effective.strftime("%m-%d-%Y")
    base = settings.pdf_base_url.rstrip("/")
    return f"{base}/CFSPREFERREDIFRROUTES_{date_str}.PDF"


async def fetch_pdf(effective: date, timeout: float = 60.0) -> bytes:
    """
    Download the CFS PDF for the given effective date.
    Raises httpx.HTTPError on network/HTTP failure.
    """
    url = pdf_url_for_date(effective)
    logger.info("Fetching PDF from %s", url)

    async with httpx.AsyncClient(follow_redirects=True, timeout=timeout) as client:
        response = await client.get(url)
        response.raise_for_status()

    logger.info("Fetched %d bytes from %s", len(response.content), url)
    return response.content


async def extract_pages_from_pdf(pdf_bytes: bytes) -> list[Page]:
    """
    Extract positioned words from every page of the PDF.
    Runs in a worker thread: pdfplumber is synchronous and slow enough to stall the event loop.
    """
    return await asyncio.to_thread(extract_pages, pdf_bytes)


def extract_pages(pdf_bytes: bytes) -> list[Page]:
    import io

    import pdfplumber

    pages: list[Page] = []
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page in pdf.pages:
            words = page.extract_words(x_tolerance=3, y_tolerance=3)
            pages.append(Page(
                words=[Word(text=w["text"], x0=w["x0"], top=w["top"]) for w in words],
                right=page.bbox[2],
            ))

    return pages
