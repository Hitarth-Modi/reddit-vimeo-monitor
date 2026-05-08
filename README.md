# Reddit to Slack Monitor

This project runs `reddit_scrape.py` every hour with the keyword `vimeo`, sends new Reddit posts to Slack, and remembers already processed posts in `processed_posts.json`.

## Project Structure

```text
project/
├── main.py
├── reddit_scrape.py
├── requirements.txt
├── processed_posts.json
└── .github/
    └── workflows/
        └── reddit-monitor.yml
```

## Local Test

Install dependencies:

```bash
pip install -r requirements.txt
```

Run without Slack:

```bash
python reddit_scrape.py --skip-slack
```

Run with Slack locally:

```bash
export SLACK_WEBHOOK_URL="your-slack-webhook-url"
python reddit_scrape.py
```

Do not commit your Slack webhook URL.

## GitHub Setup

1. Create a new GitHub repository.
2. Push this project to GitHub:

```bash
git init
git add .
git commit -m "Add Reddit Slack monitor"
git branch -M main
git remote add origin https://github.com/YOUR_USERNAME/YOUR_REPO_NAME.git
git push -u origin main
```

3. Add the Slack webhook secret:
   - Open your GitHub repository.
   - Go to `Settings`.
   - Go to `Secrets and variables` > `Actions`.
   - Click `New repository secret`.
   - Name: `SLACK_WEBHOOK_URL`
   - Value: your Slack Incoming Webhook URL.
   - Click `Add secret`.

4. Optional but recommended: add a Reddit user agent secret:
   - Name: `REDDIT_USER_AGENT`
   - Value example: `python:reddit-to-slack-monitor:v1.0 by /u/your_reddit_username`

5. Manually test the workflow:
   - Go to the `Actions` tab.
   - Select `Reddit Monitor`.
   - Click `Run workflow`.
   - Click the running workflow to watch logs.

6. Check logs:
   - Open the latest workflow run.
   - Open the `monitor` job.
   - Look for logs like:
     - `[Start] Reddit monitor started.`
     - `[Results] ... results found after filters.`
     - `[Slack] Sent batch ... successfully.`
     - `[Duplicates] ... already processed posts skipped.`

The workflow also runs automatically every hour using:

```text
0 * * * *
```
