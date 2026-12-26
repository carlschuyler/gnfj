# Third-party notices

## GeoNames

The place data in `src/gnfj/personas/data/` (places of 5,000 people or more, countries' and
regions' names, US ZIP code centres) is derived from [GeoNames](https://www.geonames.org/),
licensed under [Creative Commons Attribution 4.0](https://creativecommons.org/licenses/by/4.0/).
`tools/places_data.py` downloads it and builds these files: the selection and format are
changed, not the data.

## Libraries

Dependencies are installed by uv (`pyproject.toml`) and npm (`package.json`; htmx, BSD Zero
Clause) and keep their own licenses. None are included in this repository.
