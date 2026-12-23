# The `openrouter` module: an AI model as a second reader

The built-in reader works on your machine and sends nothing anywhere. This module adds an AI model of your choice behind
it, through [OpenRouter](https://openrouter.ai) and with your own key:

- **Read** asks the model for your fields when the built-in reader could not read a document.
- **Compare** now and then has the model read a document that was read well, and counts where the two differ.

**It is off until you add it, and it sends pages out.** With an action on, the pages it is asked about go to OpenRouter and
to the company that runs the model. Only the pictures of the pages and the names of your fields are sent: not the email,
its sender or subject, the file's name, or anything about the job. `privacy` limits which companies may get them.

```bash
python -m smpldoc plugin-add acme ai openrouter actions=read model=MAKER/MODEL key-file=/run/secrets/openrouter_key \
  fields=customer:name,invoice_number:text,total:amount,due:date
python -m smpldoc plugin-test acme ai       # one call with a blank page: the key, the model, the privacy setting and the form
```

It needs the data folder at **feature level 3** ([UPGRADES.md](../UPGRADES.md#feature-level)). What a plugin is and how it
is kept apart: [PLUGINS.md](../PLUGINS.md).

## Settings

| Setting | Default | What it does |
|---|---|---|
| `actions` | required | `read`, `compare` or `read,compare` |
| `model` | required | The model's name on OpenRouter. It must read images and support structured outputs |
| `key-file` | required | The absolute path of a file that holds your OpenRouter API key, such as `/run/secrets/openrouter_key` |
| `fields` | required for **Read** | What to read, each with its type, at most 20: `customer:name,total:amount`. A name is lowercase letters, digits and `_`, and says what to look for |
| `privacy` | `zero-retention` | Which companies may run the model. `zero-retention`: only ones that do not keep your pages. `no-training`: they may keep them for a while and never train on them. `any`: no limit |
| `daily-limit` | `40` | The most calls in one day (UTC), kept across restarts. One document takes one call, or two when the first answer is refused. With both actions on, **Compare** uses at most half of it |
| `endpoint` | OpenRouter | The `https` address of your own gateway that speaks the same API |

**The types.** Each has one exact meaning, which the model is told and the container checks:

| Type | Meaning |
|---|---|
| `text` | Exactly as printed, whole |
| `name` | The full name of a person or a company: every given name and family name that is printed |
| `date` | One date, as printed |
| `amount` | One amount of money, as printed, with its sign |
| `number` | One number, as printed |
| `email` | One email address |

**Choosing a model.** OpenRouter's [model list](https://openrouter.ai/models) can be filtered by image input and structured
outputs. Free models have `:free` at the end of their name; most of them need `privacy=any`, and OpenRouter limits how many
calls they take in a day. `plugin-test` says when no company offers a model under your privacy setting. Set a spending limit
on the key at OpenRouter too.

## Read

| Setting | Default | What it does |
|---|---|---|
| `read.when` | `failed` | `failed`: the built-in reader gave up on the document, or found next to no words on it. `unsure`: also when one of your fields was not found, or its print was hard to read |
| `read.then` | `hold` | `hold`: a job with values from the model waits for a person. `rules`: your rules act on it at once, unless something in the answer is unclear |

- The model only **adds** values. A value the built-in reader found is never replaced; when the two differ, the job waits.
- At most the first 5 pages of a document are sent, as pictures. TIFF files, files with a password, and files over the
  page or size limit are not sent.
- **The job always carries on.** When the model cannot be reached, refuses, has used up its limit or gives a bad answer,
  the job is held for a person with everything that was read.
- The job's page says that a model was asked, and its **History** says which fields it added and which were unclear.

## Compare

| Setting | Default | What it does |
|---|---|---|
| `compare.how-often` | `light` | `light`: about 1 job in 100. `medium`: 1 in 10. `heavy`: 1 in 2 |

It takes one document, of up to 5 MB, of a job that is done and that the built-in reader read well. The model is asked for your `fields` and
for the labels that were found, and each value is counted:

| Result | Meaning |
|---|---|
| `same` | Both read the same. `1.234,50 €` and `1,234.50` are the same amount, and `3 May 2026` and `2026-05-03` the same day |
| `different` | They read it differently. One of the two is wrong |
| `only-ai` | Only the model found it |
| `only-built-in` | Only the built-in reader found it |

It runs beside the engine, so no job waits for it, and **it never changes a job**. The job's **History** shows each
difference. **Admin → Plugins** and `plugins COMPANY` show the running total, such as `188 of 194 values the same in 41
documents`; a new model starts a new total. `/metrics` has the same counts ([OPERATIONS.md](../OPERATIONS.md#metrics)).

## How an answer is checked

A model can chat, give half a value or make one up. So it never gets an open question. It gets a form with exactly your
fields, and for each value it must also copy the whole printed line the value stands on. Then the container checks:

| Check | Refused |
|---|---|
| The form | Anything that is not the form: other text, a missing or an extra field, a field twice |
| The line | A value that does not stand, whole, in the line the model copied. `4471` is not whole in `INV-4471` |
| Cut short | A name when the line goes on with more of it: `Maria` from `Customer: Maria Lopez`. An amount without the minus sign printed in front of it |
| The type | An amount, a date, a number or an email address that is not one |
| The text | Line breaks, hidden characters, more than 500 characters |

A refused value is asked for **once more**, with the reason. If it is refused again it is left out, and the job waits for a
person. When the built-in reader found words on the page, a value that is not among them is kept but marked `not on the
page`, and the job waits.

What a page says is data. The model can only fill in the form, so text on a page cannot make it or the container do anything
else. `tests/test_answer_form.py` and `tests/test_second_reader.py` hold every one of these cases.

## When something is wrong

| What you see | What it means |
|---|---|
| `AiKeyRefused` | The key file cannot be read, does not hold a key, or OpenRouter refused the key |
| `AiNoCredit` | The OpenRouter account has no credit for this model |
| `AiNoModel` | No company offers this model with your privacy setting, images and structured outputs |
| `AiBusy` | The model is busy or its limit is reached. It is tried again with the next document |
| `AiDown` | OpenRouter could not be reached, or answered with an error |
| `SD-PLUG-102` | Three calls in a row failed. The action is paused for 15 minutes, then tried again ([ERRORS.md](../ERRORS.md#sd-plug-102)) |
| `SD-PLUG-104` | The daily limit is used up ([ERRORS.md](../ERRORS.md#sd-plug-104)) |
