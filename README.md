# Handover Defect Hub

A Streamlit application that extracts defect records from project handover PDFs. It reads digital text or uses OCR, puts extracted records in a review queue, and exports approved records from PostgreSQL to Excel.

![Upload, extract and validate, review, then report and export](docs/assets/workflow.svg)

## Run locally

Install Python 3.11 or newer, Docker Compose v2, and Tesseract with Vietnamese and English language data.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Set your local database password in both `POSTGRES_PASSWORD` and `DATABASE_URL`. Set `OPENROUTER_API_KEY` and `MODEL_ID` in your local `.env` if you want to run AI extraction. Extraction sends data to the configured provider and may incur charges. Use a synthetic PDF for testing.

```bash
docker compose up -d --wait postgres
alembic upgrade head
docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL'
INSERT INTO public.projects (ten_du_an)
VALUES ('Demo Project')
ON CONFLICT (ten_du_an) DO NOTHING;
SQL
python -m streamlit run app/main.py --server.address 127.0.0.1
```

Open <http://127.0.0.1:8501>. Upload a synthetic PDF, review the extracted records, confirm a record, and export the report.

The [hosted demo](https://handover-uat.streamlit.app/) is maintained separately. This checkout is for local development and includes a PDF comparison view.

## Run tests

```bash
python -m unittest discover -s tests
```
