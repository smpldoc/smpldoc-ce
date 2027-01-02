# Types, tags and values

Every document gets a **type** as it is read, before any rule runs. It costs next to nothing: a few patterns over text that
was read anyway, on this machine, with no model and no network.

## The types

| Type | What it covers |
|---|---|
| `bill` | Bills and invoices |
| `receipt` | Receipts |
| `statement` | Bank and account statements |
| `order` | Purchase orders and quotes |
| `delivery` | Delivery notes and packing slips |
| `contract` | Contracts, leases and agreements |
| `resume` | Resumes and CVs |
| `identity` | Passports, licences and other IDs |
| `document` | Anything else |

A document that is none of the eight for sure is a `document`, never a guess. A person can change the type on the job's page.

## Your own tags

A **tag** is a name for documents you know, found by the words that are always printed on them. Add one in the portal under
Admin, Types, or with a command:

```bash
python -m smpldoc tag-add acme power-bill type=bill 'marker=Pacific Power' marker=kWh
python -m smpldoc tag-add acme bank-change 'marker=changed our bank details'
python -m smpldoc types acme                    # the types, and your tags
python -m smpldoc tag-delete acme bank-change
```

- **Every** marker has to be on the document. Capitals and line breaks do not matter, and a marker matches whole words.
- `type=` says what the document is, and wins over the built-in patterns. Leave it out to only add the tag.
- A document can have several tags. A mailbox can have 50, each with 1 to 10 markers.
- Documents read from then on are checked. **Read again** on a job checks an older one.

Tags need the data folder at feature level 4 ([UPGRADES.md](UPGRADES.md#feature-level)). A new data folder starts there.

## Use them

The type, the tags and what to look at are values of the document, so a rule reads them like any value
([ROUTING.md](ROUTING.md)). The portal's Automations page offers them as a list.

| Value | Holds |
|---|---|
| `smpldoc.type` | The type |
| `smpldoc.tag` | A tag, once for each tag found |
| `smpldoc.folder` | The folder it is in ([FOLDERS.md](FOLDERS.md)) |
| `smpldoc.check` | What a person should look at: `no total found` on a bill or a receipt, or `could not be read` |

```bash
python -m smpldoc rule-add acme "Bills to accounts" forward:accounts 'value.smpldoc.type=^bill$'
python -m smpldoc rule-add acme "Bank details" hold 'value.smpldoc.tag=^bank-change$'
```

## Values

Two ways, side by side:

- **`Name: value` on one line**, for any name.
- **Labels smpldoc knows**, with the value beside or under them, the way most invoices are laid out: `invoice_number`,
  `order_number`, `quote_number`, `delivery_number`, `account_number`, `invoice_date`, `due_date`, `date`, `amount_due`,
  `subtotal`, `tax` and `total`. A receipt also gives `merchant`. A value is kept only when it has the right shape: a date is
  a date, an amount is money. Anything else is left out.
- **The company, date, total and number of an invoice or receipt**, reasoned from the whole page wherever they are printed, as
  `company`, `date`, `total` and the document's number (`invoice_number`, `receipt_number` and so on). These four have one answer
  each, so a known label gives the other values only: `due_date`, `subtotal`, `tax`, and the quote, delivery and account numbers.
  Where the page gave no sure answer to one of the four, it is left out.

A person can put a value right, or add one, on the job's page or with `correct acme JOB_ID total=12.50`. The history says which
values were changed and by whom, never what they were.

## What is read

PDF, TIFF, JPEG and PNG files, plain text, Word files (`.docx`), and an email that has only an HTML version. Any other file is
kept as it came.
