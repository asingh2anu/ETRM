# Use an official Python runtime
FROM python:3.11-slim

# avoid interactive tz prompts during apt-get
ENV DEBIAN_FRONTEND=noninteractive

# install system deps required by pdf/image/tesseract/camelot etc.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
    build-essential \
    git \
    poppler-utils \
    tesseract-ocr \
    ghostscript \
    libxml2-dev \
    libxslt-dev \
    curl \
 && rm -rf /var/lib/apt/lists/*

# set a working dir
WORKDIR /app

# copy only dependency files first for caching
COPY requirements.txt /app/requirements.txt
# If you also have pyproject.toml/pipfile, copy them as appropriate.

# install python deps
RUN pip install --upgrade pip \
 && pip install --no-cache-dir -r /app/requirements.txt

# copy project (ignore .venv, .git via .dockerignore)
COPY . /app

# expose the port used by the app (uvicorn)
EXPOSE 8000

# default command to run the FastAPI app with uvicorn
# Adjust worker count if you want more.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
