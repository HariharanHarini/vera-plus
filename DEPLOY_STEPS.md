# HOW TO SUBMIT — Exact Steps

## What you are submitting
A public URL (like https://vera-plus.up.railway.app) where the judge can
call your bot's 5 endpoints live.

---

## STEP 1 — Create a GitHub account (if you don't have one)
Go to https://github.com and sign up. It's free.

---

## STEP 2 — Create a new GitHub repository

1. Go to https://github.com/new
2. Repository name: vera-plus
3. Keep it Public
4. Click "Create repository"

---

## STEP 3 — Upload these files to GitHub

On the new repo page, click "uploading an existing file" link.

Drag and drop ALL these files from this zip into the upload box:
  - bot.py
  - requirements.txt
  - Procfile
  - submission.jsonl
  - README.md
  - conversation_handlers.py

Click "Commit changes" (green button at the bottom).

---

## STEP 4 — Deploy on Railway

1. Go to https://railway.app
2. Click "Start a New Project"
3. Click "Deploy from GitHub repo"
4. Sign in with your GitHub account
5. Select your "vera-plus" repository
6. Railway will start deploying automatically (takes ~2 minutes)

---

## STEP 5 — Add your Anthropic API Key

In Railway dashboard:
1. Click on your project
2. Click the "Variables" tab
3. Click "Add Variable"
4. Name:  ANTHROPIC_API_KEY
   Value: sk-ant-api03-XXXXXXXXXX   ← your actual key
5. Click "Add" — Railway will redeploy automatically

If you don't have an Anthropic API key:
  Go to https://console.anthropic.com → API Keys → Create Key

---

## STEP 6 — Get your public URL

1. In Railway, click "Settings" tab
2. Click "Generate Domain"
3. You will get a URL like:
   https://vera-plus-production.up.railway.app

Copy this URL.

---

## STEP 7 — Test it works (paste in browser)

Open your browser and go to:
  https://YOUR-RAILWAY-URL.up.railway.app/v1/healthz

You should see:  {"status":"ok", ...}

If you see that — your bot is LIVE and ready to submit!

---

## STEP 8 — Submit on the portal

Go back to the submission portal (Step 3 of 5).
Paste your Railway URL:
  https://vera-plus-production.up.railway.app

Click Submit / Next.

DONE!

---

## Troubleshooting

Problem: Railway shows "Build Failed"
Fix: Make sure requirements.txt and Procfile are uploaded to GitHub

Problem: /v1/healthz shows an error
Fix: Check that ANTHROPIC_API_KEY variable is set in Railway → Variables tab

Problem: Don't have an Anthropic API key
Fix: Go to https://console.anthropic.com → Sign up → API Keys → Create Key
