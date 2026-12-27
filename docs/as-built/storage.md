# As built: storage

Where everything is kept, and how nothing changes without a record ([ARCHITECTURE.md](../ARCHITECTURE.md#the-journal)).

### `journal` 1.0.1

*Since 0.1.0.* An append-only list of events, one file each, where every event holds the hash of the one before.

- An event is on the disk before the write returns. A file is never written over and becomes read-only.
- One writer at a time, so a command beside the running container shares the same list without gaps.
- `journal-verify` finds an edited, missing or reordered event.

**Expected tests**

- `tests/test_journal.py` (`HashChain`, `FileJournalContract`, `FileJournalGuarantees`, `VerifyCommand`): the shared contract holds; each kind of damage is caught and named; a half-written file from a crash is ignored

### `journaled-store` 1.5.0

*Since 0.1.0.* Every change is an event first. The database is a view that can be rebuilt.

- A change is tried, written to the journal, and only then kept in the database.
- A refused or repeated change writes no event. A person's correction is an event that names the values, never what they were.
- `restore` rebuilds the database, `replay` shows an earlier moment in a separate file, and `job-rewind` puts one job back
  with a new event.

**Expected tests**

- `tests/test_entries.py` (`StoreTest`): a correction changes one document's values only, and none while something is on its way
- `tests/test_journaled_store.py` (`EveryWriteIsAnEvent`, `TheDatabaseIsAView`, `NoOtherWayIn`): a replay gives exactly the same database; a crash between the two writes is repaired; no other code can write
- `tests/test_restore.py` (`LookBack`, `PutAJobBack`, `Commands`): a lost database comes back; a broken journal or a running container stops it before anything is touched

### `store-sqlite` 1.5.0

*Since 0.1.0.* Jobs, documents, values, rules and history in one SQLite file.

- Every query names the company, so none reads across companies.
- A write outside the journal is refused.
- Holds tags, folders and the held notice as entries of one kind.
- Search looks at a job's subject, sender, file names and values.

**Expected tests**

- `tests/test_adapters.py` (`SqliteStoreTest`, `SqliteStoreOnDiskTest`): the shared `StoreContract` holds in memory and on disk, and nothing crosses companies
- `tests/test_feature_level.py` (`OlderVersionsCanStillOpenTheDatabase`): the file keeps the columns older releases write

### `blob-fs` 1.0.1

*Since 0.1.0.* Original documents in the data folder, named by the SHA-256 of their content.

- The same file is stored once for each company.
- A file is on the disk before the write returns. It is checked against its name when it is read: a damaged one counts as
  missing, and storing the same document again puts it right.
- Company ids and names are checked, so neither can point outside the folder.

**Expected tests**

- `tests/test_adapters.py` (`FileBlobTest`): bytes come back exactly; another company, an unknown name and a hostile name find nothing; a file is flushed before it is named, and a damaged one is never handed out

### `blob-s3` 1.2.2

*Since 0.1.0.* The journal, originals and bundles in an S3 bucket ([CONFIG.md](../CONFIG.md)).

- An object is taken whole or not at all.
- Journal events are written create-only, so a second writer fails instead of writing over one.
- A bundle's files go under a new version, and the pointer to it is written last.
- A new container on the same bucket runs `restore` and carries on. The bucket needs list, read and write, never delete.

**Expected tests**

- `tests/test_s3_storage.py` (`ObjectClient`, `S3JournalContract`, `S3BlobContract`, `S3BundleStoreContract`, `TheContainerIsOnlyAWorker`): the same contracts as the folder; two writers never write over an event; a new container rebuilds everything; no key leaves the prefix

### `storage-copy` 1.0.2

*Since 0.1.4.* Moves an install between the data folder and a bucket ([RECOVERY.md](../RECOVERY.md#between-folder-storage-and-a-bucket)).

- Refused while the container runs, when the target already has a journal, or when the source's journal is broken.
- Documents and bundles are copied first, the journal last. A copy that was cut short can be run again.
- The source is never changed, and the copy is checked at the end.

**Expected tests**

- `tests/test_storage_copy.py` (`StorageCopy`, `R2Region`): both directions carry everything and can be restored; each refusal writes no journal

### `feature-level` 1.3.0

*Since 0.1.2.* Lets an operator go back to the release before ([UPGRADES.md](../UPGRADES.md#feature-level)).

- A new kind of event is written only after the operator raises the level with `feature-level raise`.
- The highest level is 4. Level 2 allows plugins, level 3 plugins with more than one action, level 4 tags, folders and the held
  notice. A new data folder starts at 4.
- A level is never lowered. An older release stops at an event it cannot read (`SD-STORE-105`) instead of guessing.

**Expected tests**

- `tests/test_feature_level.py` (`EventVersions`, `WritingByLevel`, `RaisingTheLevel`, `OlderVersionsCanStillOpenTheDatabase`, `Commands`): below a level the old shape is written; an unreadable event stops everything after it; the command warns before it raises

### `aws-signing` 1.0.0

*Since 0.1.0.* Signs requests to S3 services (Signature Version 4) with the standard library only.

- Also signs a session token and a port that is not the usual one.
- The secret key is never part of a header.

**Expected tests**

- `tests/test_sigv4.py` (`SigV4Test`): the signatures equal the ones in AWS's own published examples

### `aws-credentials` 1.1.1

*Since 0.1.0.* Finds the credentials for a bucket ([IDENTITY.md](../IDENTITY.md)).

- Looks in this order: the environment, a key file named by `AWS_SHARED_CREDENTIALS_FILE`, an ECS task role, an EC2 role.
- EC2 uses IMDSv2 only. The two metadata addresses are fixed in the code.
- A profile that would run a command, take a role or sign in is refused. `~/.aws` is not read unless it is named.
- Temporary credentials are renewed before they end.

**Expected tests**

- `tests/test_aws_creds.py` (`CredsTest`, `SharedCredentialsFileTest`): each source works; half a key pair is an error; no error quotes a key or a line of the file
- `tests/test_identity_doc.py` (`IdentityGuideTest`): the access policies in the guide grant what the code uses and no more
