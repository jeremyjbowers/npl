# Security policy

The National Pastime League site ([nationalpastime.org](https://nationalpastime.org)) is a small league application. Jeremy Bowers maintains it: [jeremyjbowers@gmail.com](mailto:jeremyjbowers@gmail.com).

There is no bug bounty.

## Reporting a vulnerability

Email Jeremy at [jeremyjbowers@gmail.com](mailto:jeremyjbowers@gmail.com). Please do not file a public GitHub issue, and do not put exploit details in a pull request.

Include:

- what is affected (URL, endpoint, or account type)
- steps to reproduce
- what an attacker could do
- your name, if you want to be credited in the fix

This is a volunteer project. A reply may take a few days. Please wait until a fix is on the live site before discussing the issue in public.

## What is in scope

The live site and the application in this repository as it runs there:

- [https://nationalpastime.org](https://nationalpastime.org) and [https://www.nationalpastime.org](https://www.nationalpastime.org)
- sign-in, sessions, and account access
- API keys, the transaction API, and the league MCP server
- access to rosters, transactions, and other league data a user should not see

Only the version deployed from `main` is supported.

## What is out of scope

- flooding or other tests that degrade the site
- phishing, social engineering, or physical access
- problems that exist only in a local development checkout
- third-party services this project does not run (hosting, email delivery, GitHub)
- scanner output that does not show a concrete effect on the live site

Good-faith reports that stay inside this scope, avoid harming other people's data, and avoid interrupting the league are welcome.
