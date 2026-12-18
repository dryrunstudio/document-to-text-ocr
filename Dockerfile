FROM apify/actor-python:3.13

# Tesseract, the open-source OCR engine, with the languages buyers can pick (docs_to_text/ocr.py LANGUAGES).
USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr \
    tesseract-ocr-eng \
    tesseract-ocr-deu \
    tesseract-ocr-fra \
    tesseract-ocr-spa \
    tesseract-ocr-ita \
    tesseract-ocr-por \
    tesseract-ocr-nld \
    tesseract-ocr-pol \
    tesseract-ocr-ces \
    tesseract-ocr-slk \
    tesseract-ocr-hun \
    tesseract-ocr-ron \
    tesseract-ocr-swe \
    tesseract-ocr-dan \
    tesseract-ocr-nor \
    tesseract-ocr-fin \
    tesseract-ocr-est \
    tesseract-ocr-lav \
    tesseract-ocr-lit \
    tesseract-ocr-slv \
    tesseract-ocr-hrv \
    tesseract-ocr-srp \
    tesseract-ocr-bul \
    tesseract-ocr-ell \
    tesseract-ocr-tur \
    tesseract-ocr-rus \
    tesseract-ocr-ukr \
    tesseract-ocr-ara \
    tesseract-ocr-heb \
    tesseract-ocr-hin \
    tesseract-ocr-ind \
    tesseract-ocr-msa \
    tesseract-ocr-vie \
    tesseract-ocr-tha \
    tesseract-ocr-chi-sim \
    tesseract-ocr-chi-tra \
    tesseract-ocr-jpn \
    tesseract-ocr-kor \
 && rm -rf /var/lib/apt/lists/* \
 && tesseract --version
USER myuser

COPY --chown=myuser:myuser requirements.txt ./

RUN echo "Python version:" \
 && python --version \
 && pip install --no-cache-dir -r requirements.txt

COPY --chown=myuser:myuser . ./

RUN python -m compileall -q docs_to_text/

CMD ["python", "-m", "docs_to_text"]
