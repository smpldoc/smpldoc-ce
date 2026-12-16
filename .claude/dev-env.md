# Dev environment

- Needed: **no**. The code is Python standard library only. Tests run in-process, with a fake relay
  on loopback and a fake S3, so `python -B -m unittest discover -s tests -t .` needs no cloud account.
  PDF and image reading uses Poppler and Tesseract inside the image, and CI tests them there.
- Releases need none either: `_manual:release` builds and publishes from GitHub Actions only.
- Deploy checks of published releases (on one machine, on AWS) are run by the maintainers outside
  this repository, so none of them needs an environment or a secret here.
