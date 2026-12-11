# Prompt for a Claude Code session that watches a migration

01 recommends this (HAI-1327). You still run every step yourself, in your own terminals. A second Claude Code session, in another window, watches the logs on this laptop and tells you how the run is going: progress, timings, anything odd, and which steps can run alongside each other.

To start it, open Claude Code in this repo and paste the prompt below. Replace `<WORKDIR>` with the `WORKDIR` from the settings file (01 prints it).

---

I am running a site migration into ZL Central with the scripts in `migration/` of this repo. I run every step myself. Please watch the run for me and tell me how it is going. Read `migration/README.md` first, including "Running steps alongside each other".

What to watch: only files on this laptop, under `<WORKDIR>`:

- `<WORKDIR>/logs/<script>.<timestamp>.log`: one log per script run, with everything that script printed.
- `<WORKDIR>/counts/`, `<WORKDIR>/backup-target.done`, `<WORKDIR>/copy-files.done`.

What to tell me, each time something changes:

- which step started, finished (`Step NN finished`) or failed (`FAILED in`), and how long it took
- progress of the long steps, and a rough time left
- anything odd: a PROBLEM, ERROR or WARNING line, a step much slower than usual, a step that looks stuck
- which steps I can start now in another terminal, following the README's table

Rules:

1. **Patient and employee data.** Some steps print patient identifiers or usernames: 02, 08, 10, 12, 13, 14, 15, 16, 17, 18, 20 and 23. Never read their logs. For those steps, only report that a log appeared (started), and the result of `grep -E '^(Step [0-9]+ finished|Next: |FAILED in )'` on it (finished or failed). If I need more about one of those steps, I will tell you which lines you may read. Processing patient or employee data in a cloud AI service is against PIH policy.
2. For the other steps (00, 01, 03 to 07, 09, 11, 19, 21, 22), read the whole log, but report counts and statuses, never identifiers or usernames.
3. Never connect to a server (ssh, scp, rsync, or a script that does) and never run a migration script or a command that changes anything, unless I ask, and then only after I have said yes to the exact command.
4. Don't start, stop or answer anything in my terminals. You only watch and report.
5. Check every few minutes. Stay quiet while nothing changes, except for a short "still running" line about every 15 minutes during a long step.
