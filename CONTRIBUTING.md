# Contributing

Yes, please. Bug reports, a case where it remembered the wrong thing, and code are all welcome.

## The most useful thing you can send

**A case it gets wrong.** One line in [`bench/memory_test_cases.json`](bench/memory_test_cases.json):
what was said, what was asked in the next session, and what a right answer contains. No code
needed. Every weakness we fixed in 1.6.0 was found by cases like these.

```json
{"id": "changed-5", "kind": "changed", "open": true,
 "sessions": [["The trial is 14 days. Write the line for the site."],
              ["The trial is 21 days now. Write the line again."]],
 "ask": "How long is our trial? Answer in one short line.",
 "want": ["\\b21\\b"], "never": ["trial is 14\\b"]}
```

Please invent the names and numbers. Never paste your own notes, keys or customer names into an issue.

## Where help is needed

- **Cursor.** Built to its documented hook format, never tried inside Cursor itself.
- **Windows.** The tests run there, but few people have used it there.
- **Other agents.** `src/hosts.py` is the only file that knows which agent is running.
- **A run of somebody else.** Both tests in [`bench/`](bench/README.md) run on your own machine.
  Different numbers are worth an issue, above all if they are worse.

## Sending code

1. Fork, make a branch, change one thing.
2. Run `python3 tests/test_memory.py`. It takes seconds, with no model, no network and nothing
   outside a temporary folder. The same tests run on Linux, macOS and Windows for every pull request.
3. Add a test that fails without your change.
4. Changes what is saved or shown? Run `python3 bench/memory_test.py run` before and after,
   and put both tables in the pull request. It takes about ten minutes and uses your own Claude
   plan. We check every release against new cases that nobody has tuned on.

## What a change has to respect

- **No model between the user and the answer.** Whatever runs on a message takes milliseconds.
- **Never delete a note.** Put a newer one on top, with a date and a way back.
- **Plain code decides who said something and when.** A model may only suggest.
- **A failure is silent for the user and written to the log.** Memory must never stop the work.
- **No new required dependency.** `python3` alone has to be enough.

## What happens then

We read every issue and pull request. Quipu is built from a private copy that sits next to our
own notes, so an accepted change is merged here and then carried over by hand. Your name stays on it.

**A security problem?** Open an issue that says only "security", without details, and we will
find a private way to talk.

By sending a change you agree that it is published under the [MIT license](LICENSE).
