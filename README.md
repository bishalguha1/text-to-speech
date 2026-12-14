# Text to Speech - Bangla & English

Paste Bengali, English or mixed text of any length and get one MP3.
Uses Token Harbor (or any OpenAI-compatible API) for the voice.

**Live site:** https://bishalguha1.github.io/text-to-speech/

## Using the website

1. Open the live site and click **Settings**.
2. Paste your Token Harbor API key (`thk_...`) and click **Save & test my key**.
   - The test lists the models your key can use and tries a short clip on both engines.
3. Paste your text, pick a voice, click **Convert to speech**, then **Download MP3**.

Your key is saved only in your own browser (localStorage). It is never in this repository,
so the public code is safe. Anyone else who opens the site has to use their own key.

## How it works

```
your text
  -> clean it          (remove markdown symbols, keep Bengali conjunct characters)
  -> split it          (into sentences; each marked Bangla or English)
  -> pack into parts   (~3,800 characters each, under the API's per-request limit)
  -> send each part to the API from your browser (3 at a time, retries on errors)
  -> join every part in order into one MP3 in your browser
  -> play / download
```

There is no word limit: long text simply becomes more parts.

**Engines**
- **Speech model** - `POST /v1/audio/speech` (e.g. `gpt-4o-mini-tts`). The Style box sets the tone.
- **Audio chat model** - `POST /v1/chat/completions` with audio output (e.g. `gpt-4o-audio-preview`).

**Language = Auto** gives each sentence Bengali or English reading instructions, so mixed text reads naturally.

## If the website can't reach the API

If "Save & test my key" says the browser could not reach the API, the provider blocks calls
made from web pages (CORS). Use the local app in this repo instead - it calls the API from
your computer, and also has free Microsoft Bangla voices (no key):

- Windows: double-click `start.bat`, it opens http://127.0.0.1:5055
- Files: `app.py`, `tts_engine.py`, `static/index.html`, `requirements.txt`
- The local app's key lives in `.env` (ignored by git - never commit it).
