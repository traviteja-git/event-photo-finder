FROM python:3.12-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
RUN useradd --system finder && mkdir /state && chown finder /state
USER finder
# One worker on purpose: guest sessions live in memory.
# One image serves three roles: guest app (default), owner page and indexer.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
