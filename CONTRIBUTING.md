# Contributing

Issues and pull requests are welcome.

```bash
docker run -d --rm -p 55432:5432 -e POSTGRES_PASSWORD=test pgvector/pgvector:pg17
python3 -m venv .venv && . .venv/bin/activate
pip install -r finder/requirements.txt pytest
PYTHONPATH=finder pytest tests
```

The tests use a small copy of the Immich tables and stand-ins for Immich and the face model.
Please also try a real selfie search before changing matching or the Immich version.

Never include real people's photos, `.env` files or face data in an issue or pull request.
