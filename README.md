# SafeRing

SafeRing answers calls from unknown numbers, so a scammer never gets to pressure the person they
are after. When it recognises a scam, the call ends before any phone rings. Every other caller is
put on hold while SafeRing rings a second phone, where a person decides what happens.

What makes it different is that second call. If a caller seems suspicious, SafeRing rings a trusted
family member instead of the person being called. They can say "ask him which bank he is calling
from", hear the answer, and end the call, while the phone of the person being called stays silent.

They can do this in two ways:

- **Any phone.** Speak, and press 1, 2 or 3. A keypad phone is enough.
- **The family app.** It opens from a private link and can be installed on a phone. It rings, shows
  what SafeRing noticed, and passes on what you type or say.

A dashboard shows both phone lines at once, and why SafeRing decided what it did. SafeRing understands
English, Hindi and Hinglish.

![The family app: a suspicious caller on hold, questioning the caller, and the scam being ended](docs/family-app.png)

## Try it for free

You need [uv](https://docs.astral.sh/uv/). No accounts or keys are needed.

```
uv sync
uv run safering demo
```

Open http://127.0.0.1:8000 and choose one:

- **Question a caller yourself.** You play Meera, whose mother is being called. Somebody is on hold.
  Ask anything, then decide. Two of the four callers are genuine, and at the end you learn who it was
  and what gave it away.
- **Be the caller**, and try to talk your way past SafeRing.
- **Watch a call** from start to finish.

![The dashboard: the caller's line on the left, the family member's line on the right](docs/dashboard.png)

If Windows reports missing modules, the folder path may be too long. Move the project to a short
path such as `C:\code\safering`.

## How it works

```mermaid
flowchart LR
  C([Unknown caller]) <--> S[SafeRing]
  S -->|scam| X([Call ended])
  S <-->|no warning signs| O([Owner's phone])
  S <-->|suspicious| G([Family member])
```

1. Twilio Conversation Relay turns speech into text and reads out the replies, on both calls.
2. Fixed rules check every sentence for 16 warning signs, such as asking for an OTP.
3. An AI model talks to the caller and rates the call. The caller hears the reply first and the check
   runs while they listen, so it adds no silence.
4. Fixed code decides. The AI can raise the risk, but it can't clear a scam the rules found.
5. On the second call, 1 takes the call, 2 ends it and 3 takes a message. Anything else that is said
   is passed to the caller as a question. If the call is taken, both phones join a Twilio conference.
6. If the family app is open, it rings together with the phone. Whichever answers first is used, and
   the other stops ringing.

SafeRing keeps listening while the caller is on hold. If they ask for a code at that point, both
calls end and the person is told why.

### Safety rules that no AI can change

- The owner is never rung for a caller who already seems suspicious.
- Taking a suspicious call needs a key or a button, because speech can be misheard.
- SafeRing never passes on anything that looks like a code or an account number, even if asked to.
- The caller is never told the name of the person asking the questions.
- SafeRing itself never asks a caller for a code, a password or an account, card or ID number. Every
  sentence the AI writes is checked before it is spoken, and such a question is replaced.
- Saying "I'm from the bank" is never enough to end a call. It does mean one more question before
  the owner is rung, and so does reporting a problem.
- The AI judges the caller only on the caller's own line, not on what the family says on theirs.

## Results

`safering eval` plays labelled calls from `evals/calls.jsonl`. 50 calls were used to improve the
rules and the AI's instructions. Another 72, half scams and half genuine, were kept aside and never used
for that.

| With the free AI, on calls kept aside | First set, 48 calls | Second set, 24 calls |
|---|---|---|
| Scams recognised before the owner's phone rang | **22 of 24** | **9 of 12** |
| The same, with the version before this one | 20 of 24 | 3 of 12 |
| The same, with the fixed rules only | 10 of 24 | 4 of 12 |
| Genuine callers treated as suspicious | 1 of 24 | 1 of 12 |
| Genuine callers hung up on | 0 of 24 | 0 of 12 |
| First word after the caller stops, typical | 0.27 s | 0.26 s |
| First word, slowest tenth | 0.58 s | 0.56 s |

The biggest change in this version: a caller who only reports a problem, such as a parcel that is
stuck, is first asked what needs to be done. Scammers name their price at that point.

Five of the 36 scams still rang the owner: three about parcels, one about a relative in trouble and one
fake support call. One of them was caught while the owner was being asked. The two genuine callers were
not cut off, but put to the guardian. The rules alone are not enough, so `safering serve`
refuses to answer real calls without an AI model.

Measured on December 27, 2026, with `qwen3-vl:4b-instruct` on a laptop with an RTX 4050 (6 GB). The
time covers SafeRing only, without the phone network, speech recognition or voice. Claude has
not been measured. The raw results are in `evals/`.

The second set was written on the day of the change, before any rule was touched, and a larger share of
it is parcel and family scams. The same author wrote all the calls and the rules, and no real recordings
were used. Treat the numbers as a check on the design, not as accuracy on real calls.

## Use the free AI on your computer

SafeRing can run a small open model through [Ollama](https://ollama.com). It costs nothing, needs no
key, and call text never leaves the computer. A graphics card with 6 GB of memory is enough.

```
ollama pull qwen3-vl:4b-instruct
uv run safering demo --brain local
uv run safering eval --brain local --save evals/results-local.json
uv run safering eval --brain local --split held_out_2 --save evals/results-local-2.json
```

A small model gets small jobs: fixed code picks what to ask next, the model puts it into words, and
its ratings are limited by the safety rules above. The caller always comes first, so the model
finishes the spoken reply before it rates the call.

## Or use Claude

Set `SAFERING_BRAIN=claude` and give the project a Claude API key:

```
ant auth login   # or put ANTHROPIC_API_KEY in .env, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
uv run safering demo --brain claude
uv run safering eval --brain claude --save evals/results-claude.json
```

This sends call transcripts to the Claude API and costs money. The default model,
`claude-opus-5-6`, requires 30-day data retention. If a reply is slow to start, SafeRing says a
short word such as "Okay" first, so the caller never hears dead air.

## Answer real calls

1. In the Twilio Console, upgrade the account, get a phone number that supports voice, and accept
   the AI features addendum in the Voice settings.
2. Under Voice geographic permissions, allow calls to the countries of your two phones.
3. Start an HTTPS tunnel or host the app, so Twilio can reach port 8000.
4. Copy `.env.example` to `.env` and fill it in.
5. Set the number's incoming call webhook to `https://YOUR-ADDRESS/twilio/voice` (HTTP POST).
6. Run `uv run safering serve`. The dashboard uses any username and your `DASHBOARD_PASSWORD`.

Give out the Twilio number, or forward unanswered calls to it. Don't forward every call from the
owner's phone: SafeRing could then no longer ring it.

**Family app.** Copy its link from the dashboard and send it only to the person you trust: whoever has
the link can question callers. To replace the link, delete `data/family-key` and restart.

**Practice for everyone.** With `PUBLIC_PRACTICE=true`, anyone can open `/practice` or ring the number
and question a practice caller, without seeing anything about real calls. At most six people can
practise at once, 150 times a day.

## Put only the practice calls online

```
uv run safering practice
```

This starts a website with nothing but the practice calls: no dashboard, no family app, no phone, no names
and no keys. It needs no AI model. The callers answer from a script, and up to 40 people can play at once.

It runs on a small free server. `render.yaml` holds the settings for [Render](https://render.com), whose free
plan sleeps after 15 quiet minutes, so the first visitor after that waits. Limited to a tenth of a processor
on our own computer, it started in 29 seconds, used 75 MB of memory, and eight people could play at once.

## Privacy

- Callers are told that the assistant is automated and that the call is transcribed.
- Real calls are saved as plain files in the `data` folder on your own computer, so a restart loses
  nothing. They are deleted after 30 days (`KEEP_CALLS_DAYS`), and you can delete any call from the
  dashboard. Demo calls are never saved.
- The family app shows suspicious calls only. Ordinary calls stay private.
- In practice calls, the real owner's name is never used and the paid AI is never called.
- If you speak your questions in the family app, your browser turns the speech into text. Some
  browsers send the sound to their maker for this.
- Twilio requests must be signed, and each phone line needs its own secret token.
- At most three calls are answered at once, 10 a day from one number and 100 a day in total
  (`MAX_CALLS_PER_DAY`), which limits cost if someone floods the number. A caller who says nothing is
  asked once and then cut off.

## Limits

- It has been tested with a pretend Twilio, not yet with real calls. Claude has not been measured.
- Installing the family app, its alerts and speaking to it have not been tried on a real phone yet.
- The family app alerts you while it is open or in the background. It can't wake a closed app, so the
  phone rings as well.
- The rules cover English, Hindi and Hinglish phrases only.
- One graphics card handles one job at a time. When three callers stopped talking at the same moment, each
  heard something within 0.9 seconds, but checking what they said took up to 4.3 seconds instead of 1.6.
- It doesn't detect cloned voices, because it only sees the transcript.
- A genuine courier who asks for a delivery code can look suspicious.

## Test

```
uv run pytest
uv run safering check
```

## Licence

MIT. The hold tone in `static/hold.wav` was generated for this project.
