# CASL compliance for outbound email

Canada's anti-spam law requires a commercial email to identify the sender and to offer a working unsubscribe. This pipeline already refuses cold email to consumers and to people who did not publish a role address. That targeting rule is unchanged. What follows is the identification, unsubscribe, and suppression behaviour on the messages the pipeline does send.

## What gets the footer

Outreach, follow-ups, and test-mode copies all go through `send_email` in `backend/agents/mailer.py`. That function appends the footer and the unsubscribe headers. The closer agent does not send email. It writes a call brief. A weather heads-up to the owner uses the same sender, so it gets the same footer, and it is not treated as a commercial message to a prospect.

Test mode still defaults to on. Every message is redirected to `TEST_RECIPIENT`. The footer is on that copy too.

## Identity settings

| Variable | Role |
| --- | --- |
| `SENDER_NAME` | The person sending. Also used as the From display name. |
| `SENDER_BUSINESS` | The business the message is sent for. |
| `SENDER_ADDRESS` | Postal mailing address. |
| `SENDER_CONTACT` | An email address or a phone number. |
| `UNSUBSCRIBE_URL` | Optional. Used only when it starts with `https://`. |

A live commercial send is refused when any of the first four is missing. The log names the missing variables. Test mode does not refuse for that reason. The test copy still shows which settings are blank.

`UNSUBSCRIBE_URL` is optional. Leave it unset. There is no hosted unsubscribe page. A non-https value is ignored and a warning is logged.

## Unsubscribe

The footer tells the recipient to reply with the word `unsubscribe`, and, when `SENDER_CONTACT` is an email address, to email that address with that subject. The message also sets `List-Unsubscribe` to a `mailto:` link aimed at `EMAIL_ADDRESS`, which is the mailbox reply detection reads.

`List-Unsubscribe-Post` (one-click) is added only when `UNSUBSCRIBE_URL` is an https URL. A mailto link alone cannot satisfy that header.

CASL says an unsubscribe must be honoured within 10 business days. This pipeline applies it immediately:

- The reply check reads the subject and body of mail from a contacted lead.
- Wording such as unsubscribe, opt out, remove-me, do not email, or a message that is only "stop" adds that address to the suppression list and sets the lead to `replied`, which stops follow-ups.
- A sentence that merely contains "stop" (for example "bus stop" or "stop by") is not treated as an opt-out.
- The next send, including one later in the same run, checks the list and does not go out.

Automatic detection needs IMAP (`IMAP_HOST`, `IMAP_USER`, `IMAP_PASSWORD`). Without it, add the address the same day with the command below. That is the manual path, and it takes effect on the next send.

## Suppression list

Suppressions live in the `suppressions` table of the same sqlite database as the leads. An entry is either one email address or a whole domain. A domain entry also blocks its subdomains. It does not block a different domain that merely ends with the same letters.

Every send path checks the intended recipient, not the test-mode redirect address. A suppressed prospect is skipped. Test mode does not deliver a copy of that message either. The lead is not marked contacted, and a follow-up is not counted.

An unsubscribe reply stores the sender's email address only. Use the domain command when a whole organisation should be excluded.

```bash
python backend/suppress.py add --email prospect@example.com --reason "asked to stop"
python backend/suppress.py add --domain example.com
python backend/suppress.py list
python backend/suppress.py remove --email prospect@example.com
```

## What this does not change

Lead-finding sources, the rule against cold email to consumers, and the test-mode default are the same as before.
