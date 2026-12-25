# Decide on sync

Part of [Set up Bloon with your user](agent-setup.md).

Bloon keeps its tasks on one computer. If the user works on the same projects
from two or more, sync keeps the lists the same on all of them. It needs a small
server they run themselves, called [Valt](https://github.com/banagale/valt).

## Should they set it up?

| Their situation | Suggest |
|---|---|
| One computer | No sync. They can add it later and keep their tasks. |
| Two or more, on the same projects | Sync |
| Two or more, with separate projects on each | No sync, unless they want one list of everything |
| A work computer and a personal one | Ask whether work tasks may be stored on a personal server. If not, or if they are not sure, leave the work computer out. |

Do not put the database in Dropbox, iCloud Drive or another shared folder
instead. That can corrupt it.

## Where should the server run?

It needs Docker Compose, about 1 GB of memory, and to be on whenever the user
works. Bloon keeps working while the server is off, and catches up later.

Look for how the user already runs services that stay on: running containers
(`docker ps`), Compose files, a home server or NAS, a VPS, or notes in their
instruction files. Suggest the first of these that fits:

1. The machine that already runs their other services, set up the same way.
2. A desktop that stays on, in a container.
3. A small cloud server.

A laptop that sleeps or travels is a poor choice.

Each of their computers must be able to reach the server. If they have a
private network such as Tailscale, use it. Otherwise, a server on the home
network works only at home. Do not open it to the internet without HTTPS.

Tell the user which machine you suggest and why, and wait for them to agree.

## Set up the server

Do this on the machine you agreed on. If you cannot reach it, give the user
these steps, or a prompt for an agent on that machine.

1. Follow [Run a server](https://github.com/banagale/valt#run-a-server) in
   Valt's README. Write the generated passwords straight into `.env`, without
   printing them.
2. To reach it from other computers, follow Valt's
   [homeserver guide](https://github.com/banagale/valt/blob/main/docs/deployment.md#homeserver-setup-lan-http--tailscale-https).
3. Ask the user to open the server's `/cloud/register` page and create their
   account, then create an API key at `/cloud/settings`. The key is shown once.
   They should keep it in their password manager and not paste it in this chat.
4. Note the address the other computers will use, such as
   `https://shelf.tail1234.ts.net` with Tailscale or `http://192.0.2.10:8443` on
   a home network.
5. Set up [backups](https://github.com/banagale/valt/blob/main/docs/deployment.md#backups).

## Connect this computer

Bloon needs the Valt client. If it was installed without it:

```bash
uv tool install bloon --with valt-sync --force
```

Ask the user to run this in their own terminal. It asks for the server address
and the key, and hides the key as they type:

```bash
bloon cloud setup
```

Then run the first pull yourself. Bloon sends nothing until this has succeeded:

```bash
bloon cloud pull
bloon cloud status
```

If this computer already had tasks, also run `bloon cloud backfill --dry-run`,
and then `bloon cloud backfill`, to send their comments, links and attachments.

## Connect the next computer

First check that `bloon cloud status` on this computer shows nothing waiting.
Then give the user this prompt for the agent on their other computer, with the
server address and their own projects filled in:

> Help me set up Bloon on this computer and connect it to my Valt server at
> `<server address>`. Read
> https://raw.githubusercontent.com/banagale/bloon/main/docs/agent-setup.md and
> follow it with me. My tasks are already on the server, so pull before you add
> projects. Use these names and prefixes: `web-app` is `web`, `billing-api` is
> `bill`.

Sync carries the tasks but not the list of projects, so the names and prefixes
must be entered the same way on each computer.

To check that it works, add a task on one computer, run `bloon cloud pull` on
the other, and look for it there. Delete it when you are done.

The [sync guide](cloud-sync.md) covers how sync behaves, moving existing data
and recovery.
