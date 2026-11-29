ARCTIC SHIFT MONITOR — GITHUB ACTIONS EDITION
============================================

This package checks the newest five Arctic Shift posts for u/ilove_foxes000
on a 10-minute schedule. New post alerts and accessible Reddit-hosted media
are sent to a Telegram chat/channel. The monitor state is saved back to this
repository so it survives between GitHub Actions runs.

IMPORTANT PRIVACY NOTE
----------------------
For the 10-minute schedule to be free on GitHub Free, this guide uses a PUBLIC
repository. That means monitor.py, workflow files, and monitor_state.json are
publicly readable. The Telegram bot token and chat ID must ONLY be stored in
GitHub Actions Secrets. Never put credentials in a file or commit them.
The target Reddit username is already public, but the fact that you monitor it
will be visible from the repository. If you prefer a private repository, use a
30-minute schedule instead and watch your included Actions compute usage.

WHAT IS INCLUDED
----------------
- monitor.py: Python monitor; uses only the standard library.
- monitor_state.json: starting state; first run records a baseline and ignores
  existing posts.
- .github/workflows/monitor.yml: manual trigger plus every-10-minute schedule.
- .github/workflows/keepalive.yml: repository heartbeat twice monthly to help
  prevent GitHub suspending scheduled workflows after 60 days without activity.

MEDIA ARCHIVING
---------------
- The monitor follows the Reddit permalink from Arctic Shift and requests the
  Reddit post JSON to find gallery_data/media_metadata.
- Gallery images are sent as files (documents) into your Telegram channel so
  they are not resized/compressed like Telegram photos may be.
- Supports Reddit-hosted images and Reddit-hosted video fallback URLs.
- If Reddit has not exposed gallery metadata yet, it retries on later checks
  for up to 24 hours.
- Files over approximately 49 MiB are skipped to stay below Telegram's bot
  upload size limit. External hosts such as Imgur/YouTube are not downloaded.
- Telegram is the archive. GitHub Actions runner storage is temporary.

STEP 1 — CREATE A GITHUB ACCOUNT / REPOSITORY
---------------------------------------------
1. Sign in at https://github.com/ (create a free account if needed).
2. Click the + icon (top right) > New repository.
3. Repository name: arctic-shift-monitor
4. Set visibility to PUBLIC (required for unlimited free standard runner use).
5. Do NOT select Add a README, .gitignore, or license; keep it empty.
6. Click Create repository.

STEP 2 — UPLOAD THESE FILES
---------------------------
1. Extract this ZIP on your computer.
2. Open your new empty repository on GitHub.
3. Click Add file > Upload files.
4. Upload monitor.py and monitor_state.json from the extracted folder.
5. Also upload the .github folder, including both workflow files:
   .github/workflows/monitor.yml
   .github/workflows/keepalive.yml
   If your browser/file picker hides dot-folders, use GitHub's file creator:
   - Add file > Create new file
   - Enter .github/workflows/monitor.yml as the filename/path and paste the
     contents from the matching local file.
   - Repeat for .github/workflows/keepalive.yml.
6. Click Commit changes. The default branch should be main.

STEP 3 — CREATE A TELEGRAM BOT
------------------------------
1. Open Telegram and search for the verified account @BotFather.
2. Send /newbot and follow its instructions.
3. Copy the bot token BotFather gives you. Keep it private.

STEP 4 — CREATE A PRIVATE TELEGRAM ARCHIVE CHANNEL
--------------------------------------------------
1. In Telegram, create a new channel (e.g. Reddit Media Archive).
2. Set the channel to PRIVATE.
3. Add your new bot as an administrator and allow it to Post Messages.
4. Send a test message in the channel after adding the bot.
5. In a browser, open the following URL, replacing TOKEN with your bot token:
   https://api.telegram.org/botTOKEN/getUpdates
6. Find the channel_post object, then chat, then id. Copy that id (often
   begins with -100). That is your Telegram chat ID.
   If getUpdates returns no channel_post, send another channel message and
   refresh. Do not share the URL/token with anyone.

STEP 5 — SAVE TELEGRAM CREDENTIALS AS GITHUB SECRETS
----------------------------------------------------
1. In the GitHub repository, open Settings.
2. In the left sidebar, choose Secrets and variables > Actions.
3. Click New repository secret.
4. Name: TELEGRAM_BOT_TOKEN
   Secret: paste the token from BotFather.
5. Click New repository secret again.
6. Name: TELEGRAM_CHAT_ID
   Secret: paste the channel chat ID from Telegram.
7. Do not put either value in monitor.py, README, or workflow files.

STEP 6 — ENABLE ACTIONS AND RUN THE INITIAL BASELINE
----------------------------------------------------
1. Open the Actions tab in your repository.
2. If GitHub asks, click I understand my workflows, go ahead and enable them.
3. Select Arctic Shift Monitor on the left.
4. Click Run workflow > Run workflow.
5. Wait for the run to finish, then check your Telegram channel.
6. You should receive an activation message. This first run only records the
   newest five post IDs; it does not alert on or download old posts.
7. Future scheduled runs will check the newest five posts every 10 minutes.

STEP 7 — TEST AND CHECK RUNS
----------------------------
- GitHub repository > Actions > Arctic Shift Monitor shows run history/logs.
- A successful monitor run should complete with a green checkmark.
- Keepalive workflow runs twice a month and updates .github/KEEPALIVE.txt.
- To stop monitoring: Actions > Arctic Shift Monitor > ... > Disable workflow.
- To change interval, edit .github/workflows/monitor.yml and change the cron.

SCHEDULE OPTIONS
----------------
Every 10 minutes (public repo):
  cron: '3,13,23,33,43,53 * * * *'

Every 30 minutes (private repo option):
  cron: '7,37 * * * *'

The private-repository option has a finite included compute allowance; each
job's billable time is rounded up to a whole minute. At 30-minute intervals
there are about 1,440 runs per month, which may fit if each run stays under
one billable minute. Check Settings > Billing > Usage for actual consumption.

LIMITATIONS
-----------
- GitHub scheduled workflows are not guaranteed to start at the exact minute;
  delays can occur during high load.
- Only the latest five posts are compared each check. More than five new posts
  between checks can be missed.
- Arctic Shift indexing can be delayed or unavailable.
- Reddit may block/rate-limit unauthenticated JSON requests.
- Media can only be archived while Reddit still serves the files. Deleted,
  restricted, non-Reddit-hosted, or oversized media may not be retrievable.
- GitHub runner files are temporary. The actual media archive lives in Telegram.
- On a public repository, workflow logs and repository files can be read by
  others. Logs are designed not to print the post title or Telegram secrets.
