# Text to Speech - Bangla & English

Paste Bengali, English or mixed text of **any length** and get one MP3.
Default voices are the free Microsoft neural voices (no API key, no quota, no word limit).

## Deploy on Vercel (one time)

1. Go to https://vercel.com/new and **Import** this GitHub repo (`text-to-speech`).
2. Leave every setting as it is (Framework: Other) and click **Deploy**.
3. Open the address Vercel gives you (e.g. `https://text-to-speech-xxxx.vercel.app`).
4. Click **Settings → Save & test**. You should hear a short Bangla test clip.

Every push to `main` redeploys automatically.

**Optional: keep strangers out.** In Vercel → Project → Settings → Environment Variables add
`ACCESS_PASSWORD` = any password, then redeploy. On the site, put the same password in
Settings → Access password (saved only in your browser).

## How it works

```
your text (any length)
  -> clean it          (remove markdown symbols, keep Bengali conjunct characters)
  -> split it          (into sentences; each marked Bangla or English)
  -> pack into parts   (~1,800 characters each)
  -> browser sends 4 parts at a time to /api/speak (Vercel function, Microsoft voices)
  -> browser joins every part in order into one MP3
  -> play / download
```

Each request is small and quick, so Vercel's per-request limits never matter, and there is
no overall word limit. Nothing is stored on the server: the MP3 lives in your browser until
you download it.

**Voices:** Bengali - Nabanita / Pradeep (Bangladesh), Tanishaa / Bashkar (India).
English - Ryan, Sonia (UK), Guy, Aria, Jenny, Andrew (US), Prabhat, Neerja (India).
**Language = Auto** switches voice sentence by sentence for mixed text.

**Tone presets:** Normal, Soft / calm, Advertisement, Drama / serious, News (speed, pitch and volume for the free voices).

**Google Gemini (optional, free tier):** real emotion and acting (e.g. "whispering", "excited", "sad").
Get a free key at https://aistudio.google.com/apikey and paste it in Settings → Gemini API key (saved only in
your browser). Gemini is called straight from the browser; Save & test picks the newest Gemini speech model
on your key. The free tier is small (about 10 requests a day, 3 a minute - each ~2,500 characters is one
request), so the page shows how many requests a text needs and waits automatically for the per-minute limit.

**My own API key (optional):** any OpenAI-compatible `/v1/audio/speech` API (e.g. OpenAI).
Key, base URL and model go in Settings, saved only in your browser.

## Files

- `index.html` - the whole website
- `api/speak.py` - Vercel function: one part of text -> MP3 (Microsoft voices via edge-tts)
- `requirements.txt`, `vercel.json` - Vercel setup
- `local-app/` - the same tool as a desktop app for Windows (`start.bat`), saves MP3s in `local-app/outputs`

Note: the Microsoft voices come from the service behind Microsoft Edge's "Read aloud".
It is free and widely used but not an official API, so Microsoft could limit very heavy use.
