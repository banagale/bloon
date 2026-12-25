# Choose the first projects

Part of [Set up Bloon with your user](agent-setup.md).

Every task belongs to a project, and the project's prefix starts its ID: with
the prefix `web`, tasks are `web-1`, `web-2` and so on. The user will read and
type these IDs every day, so agree on them before you create anything.

## Find the active projects

Use what you know about the user's recent work first. To check it against Git,
list the repositories they committed to in the last 60 days, busiest first.
Replace `~/code` with the folder where they keep their repositories:

```bash
find ~/code -maxdepth 4 -name .git -type d -prune 2>/dev/null | while read -r dir; do
  repo=${dir%/.git}
  n=$(git -C "$repo" log --all --since=60.days --author="$(git -C "$repo" config user.email)" --oneline 2>/dev/null | wc -l)
  [ "$n" -gt 0 ] && echo "$n $repo"
done | sort -rn | head -8
```

It counts only commits made with the email each repository uses now, so check
the result with the user.

Not every project is a repository. Ask whether something is missing, such as
writing, operations or a side project.

## Propose about five

Five is enough to start with. The user can add the rest when they need them.
Show what the IDs will look like:

| Project | Folder | Prefix | Its first tasks |
|---|---|---|---|
| `web-app` | `~/code/web-app` | `web` | `web-1`, `web-2` |
| `billing-api` | `~/code/billing-api` | `bill` | `bill-1`, `bill-2` |
| `notes` | none | `nt` | `nt-1`, `nt-2` |

To pick a good prefix:

- Use two to four letters that are easy to say and type. Digits are allowed
  after the first letter. Punctuation is not.
- Give each project a different one.
- Avoid the keys of their issue tracker. If they have Linear or Jira issues like
  `WEB-12`, a Bloon task called `web-12` would be confusing.

Changing a prefix later changes every ID in that project, so it is worth a
moment now.

## Create them

Run these from the home directory. They add nothing to the repositories:

```bash
bloon project add web-app --prefix web
bloon project set-path web-app ~/code/web-app
bloon project list
```

If `project add` reports that it found an existing prefix, keep that prefix. It
comes from tasks synced from another computer.

## Offer to connect each repository

With a `project-config.yaml` in the repository, `bloon add` and `bloon ready`
know the project from the directory. Without it, they need `-p web-app`. The
file names a folder on this computer, so ask which the user prefers:

- **Only for them.** Keep the file out of Git. This suits a repository they
  share with other people:

  ```bash
  cd ~/code/web-app
  echo project-config.yaml >> .git/info/exclude
  bloon init --yes
  ```

- **Commit it.** Run `bloon init --yes` and let them review the file first.
- **No file.** Use `-p web-app`.

`bloon init --dry-run` shows what it would write. It reuses the name and prefix
you registered. See [Project setup](project-setup.md).

## Offer some first tasks

An empty list is hard to judge. Ask what they are in the middle of, and offer
to add one or two tasks per project from the answer:

```bash
bloon add "Check the login redirect on mobile" -p web-app --priority high
```

If a repository has a TODO file, `bloon bootstrap -p web-app --scan --dry-run`
lists candidates when run inside it. Add only the ones they pick.
