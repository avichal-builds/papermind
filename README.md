<div align="center">

# PDF Helper

**Upload a PDF and ask it anything.**

[![PDF Helper demo](docs/demo.gif)](docs/demo.mp4)

[▶ Watch the 15-second video](docs/demo.mp4)

Made by **Avichal** · [LinkedIn](https://www.linkedin.com/in/avichal-tiwari-366730253/)

</div>

## Features

- Your own account, documents and chat history
- Chat with a PDF and get answers with page numbers
- Exact word and phrase counts
- Questions generated from any page or paragraph
- Reasoned estimates when the answer is not written in the document, clearly labelled
- Read the PDF next to your chat
- Mobile friendly and installable as an app

![Chat screen](docs/screenshot.png)

## Built with

Python, Flask, SQLite, Google Gemini, pypdf, and plain HTML, CSS and JavaScript.

## Run it

```bash
git clone https://github.com/avichal-builds/pdf-helper.git
cd pdf-helper
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
echo "GEMINI_API_KEY=your-key" > .env      # free key: https://aistudio.google.com
.venv/bin/python app.py                    # open http://127.0.0.1:5000
```

Command line version: `.venv/bin/python pdf_agent.py file.pdf`

## Install as an app

Open the site and press **Install app**. If your browser shows instructions instead, follow them
(Chrome: menu → Install app; iPhone: Share → Add to Home Screen). On a phone this needs the app to be
hosted with HTTPS.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `GEMINI_MODEL` | `gemini-3.8-flash` | Falls back to `gemini-3.5-flash-lite` when busy or out of quota |
| `QUESTIONS_PER_DAY` | 50 | Per user |
| `UPLOADS_PER_DAY` | 10 | Per user |
| `PORT` | 5000 | Local port |

PDFs up to 100 pages and 15 MB are sent to the model whole. Bigger ones are searched as text, so scanned
pages in them cannot be read. Uploads are limited to 50 MB.

## Privacy and deployment

- Data is stored in `data/` and is not encrypted.
- On Gemini's free tier, Google may use what you send to improve its products. Don't upload private documents.
- The app listens only on your computer. Before putting it online, add HTTPS (set `HTTPS=1`), a production
  server running a single process, restricted signup and rate limits.
