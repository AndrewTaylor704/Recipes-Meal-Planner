# Scheduled tasks

Two things in this project are meant to run unattended via Windows Task Scheduler,
not by hand: the full data rescrape, and the automated weekly meal-plan email.

## Full rescrape (`run_full_refresh.py`)

Fetches fresh data from every recipe site and supermarket, then reloads the database
- can take several hours. **Tesco, Sainsbury's, Asda, and Waitrose need a real,
visible Chrome window** and drive simulated mouse/keyboard input to get past bot
detection, so this only works in an interactive login session with a display, not as
a "run whether logged on or not" background service task - don't use the machine for
anything else needing mouse/keyboard focus while it runs.

```
schtasks /create /tn "MealPlannerFullRescrape" ^
  /tr "\"<repo>\.venv\Scripts\python.exe\" \"<repo>\run_full_refresh.py\"" ^
  /sc monthly /st 06:00
```

(Also triggerable ad hoc from the Streamlit app's "📡 Data & scraping" panel - see
`mealplanner/rescrape_control.py`.)

## Automated meal-plan email (`mealplanner/scheduled_report.py`)

Builds a fully-automated plan (`generate_plan()` - no shortlist/picking, since there's
no one to pick) on whatever cadence you set, and emails it as a PDF attachment plus a
plain-text/HTML summary. Each dinner in the email has a "Reject & get alternative"
link that opens the Streamlit app (must be running) to swap that one meal and shows
the updated plan.

### One-time setup

1. **Configure the plan/email settings** - create `scheduled_report_config.json` in
   this directory (gitignored, never committed):
   ```json
   {
     "family_size": 4, "num_meals": 7, "calories_per_person_per_meal": 650,
     "supermarkets": ["aldi"],
     "recipient_email": "you@example.com", "sender_email": "you@example.com",
     "smtp_host": "smtp.gmail.com", "smtp_port": 465,
     "schedule": {"frequency": "weekly", "day_of_week": "SUN", "time": "07:00"}
   }
   ```
   (`mealplanner/scheduled_report_config.py` fills in any field you omit from
   `DEFAULTS`.) `smtp_host`/`smtp_port` above are Gmail's; adjust for your provider.

2. **Set the SMTP app password** (never stored in the config file) - a normal account
   password won't work with most providers once 2FA is on; generate an app-specific
   password from your email provider instead, then:
   ```
   setx MEALPLANNER_SMTP_PASSWORD "your-app-password"
   ```
   `setx` persists it for future sessions/reboots - close and reopen your terminal
   (and restart the Scheduled Task's context) for it to take effect.

3. **Create the Scheduled Task** from the cadence in your config:
   ```
   .venv\Scripts\python.exe setup_schedule.py
   ```
   Re-run this any time after editing `schedule` in the config to update the task.

### Manual test run

```
.venv\Scripts\python.exe -m mealplanner.scheduled_report
```

Confirms the email arrives with a working PDF attachment before trusting the
scheduled task to send it unattended.

### Checking on it

```
schtasks /query /tn "MealPlannerScheduledReport" /v /fo LIST
```
