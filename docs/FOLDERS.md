# Folders, uploads and the portal's desk

A **folder** is a place documents land: a client, a team, a job opening. It has a short name, a title, and ways in.

## What lands in a folder

The first of these that fits:

1. **Its address.** Mail to `you+acme@...` lands in the folder `acme`.
2. **Its senders.** Mail from an address or a domain you listed.
3. **Its types.** Documents of a [type or tag](TYPES.md) you listed.

A person can also move a document from its page, and it stays there when it is read again.

```bash
python -m smpldoc folder-add acme client-a title='Client A' senders=client-a.example forward=client-a-books
python -m smpldoc folder-add acme resumes types=resume,identity people=kim@example.com
python -m smpldoc folders acme
python -m smpldoc folder-delete acme client-a      # its documents stay
```

Saving a folder with a name that exists replaces it. The portal does the same under Admin, Folders. Folders need feature level 4
([UPGRADES.md](UPGRADES.md#feature-level)). A new data folder starts there.

## Who may open one

With no `people`, everyone who signs in to the portal. With `people`, only those sign-in addresses and admins: for anyone else
its documents are on no list, in no search and at no address. Mail to a private folder's address is private from the start, also
while it is held.

## On the Jobs page

- Each folder shows how many documents wait in it, ready or held.
- **Forward** on a row sends the document to the folder's forward target in one press. **Close** puts it away.
- Search looks at the full text of every document you may open ([ASK_AI.md](ASK_AI.md)).

A job's own page shows the document beside what was read from it, so a person can compare and correct. A scan can be downloaded
as it came, or as a searchable PDF.

## Upload

**Upload** takes PDFs, scans, photos, Word files and text, into a folder you choose. On a phone it can take the photo. Each file
becomes a job from the person who sent it and is read right away. All files together may be as large as
`SMPLDOC_MAX_MESSAGE_BYTES` ([CONFIG.md](CONFIG.md)).

## Hand a folder to another app

Many business apps read documents sent to an address of their own. Add that address as a forward target and choose it as the
folder's Forward button, or let an automation forward a type by itself. A TIFF goes out as a searchable PDF. Check what the app
asks for: some accept mail only from an address registered with them, which is `SMPLDOC_MAIL_FROM` here.

## Hear that something is held

```bash
python -m smpldoc notify-held acme ops             # a forward target; `off` stops it
```

One short email for each document that waits for a person. It names the mailbox and the job, and nothing from the document.
