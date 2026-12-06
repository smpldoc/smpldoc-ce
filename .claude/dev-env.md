# Dev environment

- Needed: **no**. The code is Python standard library only. Tests run in-process, with a fake relay
  on loopback and a fake S3, so `python -B -m unittest discover -s tests -t .` needs no cloud account.
  PDF and image reading uses Poppler and Tesseract inside the image, and CI tests them there.
- Releases need none either: `_manual:release` builds and publishes from GitHub Actions only.
- Needed later: **one thing.** The `aws-smoke` check (`_manual:ops`) needs a throwaway AWS account
  with SES in sandbox mode, one bucket and one small container. Revisit when the `s3-inbox` adapter
  is tested against a real bucket.
