from pathlib import Path

from citry import Citry
from citry.contrib.django import secret

citry_app = Citry(
    autodiscover=True,
    dirs=[Path(__file__).resolve().parent / "components"],
    secret=secret(),
)
