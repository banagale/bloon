# Security Policy

## Reporting a vulnerability

Please report security issues privately through GitHub's private vulnerability reporting: open the repository's **Security** tab and choose **Report a vulnerability**. Do not open a public issue for a vulnerability.

Include the bloon version (`bloon --version`), what you did, what you expected and what happened. A minimal reproduction helps most.

## What to expect

This is a small project maintained in spare time. Reports are acknowledged as soon as practical, and a fix or a decision is shared in the private advisory thread before anything is made public.

## Scope

Bloon is a local CLI that stores tasks in a SQLite database on your machine. Reports of interest include:

- Rendering of task content (comments, attachments, references) in `bloon view` or `bloon serve` that lets untrusted text run script or reach outside the page.
- Path handling in attachments, exports or `@path` arguments that reads or writes outside the intended location.
- Hooks or installers that modify files or settings beyond what their documentation says.
- Anything that leaks credentials, for example the cloud sync API key.

Cloud sync talks to a self-hosted Valt server that you run yourself; report server issues in that project.
