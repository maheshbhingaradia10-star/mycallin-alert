> Deployment disabled pending an authorized source. SlotWatch prohibits scraping in its [terms](https://www.slotwat.ch/terms), and CheckVisaSlots returned HTTP 403 from Cloudflare. Do not enable the polling workflows against these sites or try to evade blocks. The public SlotWatch live page has its own refresh and can be used directly in a browser.

# Hyderabad H-1B stamping phone alerts

This watcher checks the visible public CheckVisaSlots and SlotWatch pages in
parallel every 120 seconds while the process is running. A matching newly seen
regular H-1B Hyderabad VAC/OFC biometrics or consular interview report can be sent as soon as either source
returns it. Dates hidden by a source stay hidden. Stale reports (over 20
minutes), ambiguous stages, cached repeats and overlapping reports are filtered.
No official portal login, credentials, screenshot uploads or booking.

Neither source is an official release event. A new appointment can disappear
before a community report or a phone call. Never assume a biometrics report is
a complete appointment. Each stage is reported independently; verify in https://www.usvisascheduling.com/.

## Enable actual calls

1. Set up [Twilio Voice](https://www.twilio.com/docs/voice/tutorials/how-to-make-outbound-phone-calls)
   with a voice-capable caller number and your own authorized recipient
   (verified in Twilio if your account requires it). Review any charges.
2. Add Actions secrets `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`,
   `VISA_CALL_FROM`, and `VISA_CALL_TO`. Both phone numbers must be E.164.
   Never paste credentials or phone numbers in this repository or chat.
3. Manually run **Hyderabad H-1B stamping alerts → test-call**, selecting the branch
   containing this workflow. Answer the phone and confirm you hear “Test only.”
   This does not read any visa source or claim an opening.
4. Run **dry-run** on the deployment runner to verify that at least one live
   public source is reachable. HTTP 401/403 is backed off, not bypassed.
5. Set Actions variable `VISA_ALERT_CHANNEL=call` only after both checks pass.
   Until then the default remains email; tests alone don't enable phone calls.

Optional: use Pushover with `PUSHOVER_APP_TOKEN` and `PUSHOVER_USER_KEY`,
run **test-push**, and choose `VISA_ALERT_CHANNEL=push` for a siren rather than a
call. For sound through mute or Focus, approve Pushover Critical Alerts on the
iPhone and enable the in-app critical behavior for high-priority messages.
The default Gmail email channel still uses `VISA_EMAIL_TO` and `SMTP_PASSWORD`.

## Speed, hosting and recovery

GitHub's best-effort 5-minute job schedule may drift or skip starts. It does
**not** provide an always-running or instantaneous monitor. For the 2-minute
poll cadence without GitHub queue gaps, run on an always-on Linux host with a
private environment and persistent state, under a supervisor that restarts it:

```sh
python visa-monitor/visa_watch.py --once --dry-run --state /tmp/visa-dry-run.json
python visa-monitor/visa_watch.py --test-call
python visa-monitor/visa_watch.py --loop --channel call --interval 120 --state state/visa-watch.json
python -m unittest discover -s visa-monitor -p 'test_*.py' -v
```

Do not run duplicate live workers on different hosts. Use Actions **Disable
workflow** and cancel current runs before switching to a standalone service.
Logs report provider acceptance, not handset ringing or answering. An uncertain
send is deliberately not repeated when durable state survives. Use an opt-in
test and verify the result on the actual device; GitHub cache is best effort.
