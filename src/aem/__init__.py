"""All Elite Moves V2.

The site is rendered from one data file (``site.json``) into plain static HTML.
Admin edits change the data through the pure functions in :mod:`aem.ops`, then
re-render only the pages they touch (see :mod:`aem.render`).

Module map:

- :mod:`aem.errors`  - the single error type every admin failure is reported with
- :mod:`aem.names`   - name rules: slugs, sort keys, move names from filenames
- :mod:`aem.model`   - the data model and its JSON (de)serialisation
- :mod:`aem.ops`     - every admin operation, as a pure function on the model
- :mod:`aem.render`  - Jinja2 rendering of public and admin pages
- :mod:`aem.storage` - S3 / local storage with optimistic concurrency
- :mod:`aem.media`   - upload validation and picture processing
- :mod:`aem.roster`  - matching names against the scraped AEW roster
- :mod:`aem.api`     - the AWS Lambda HTTP handler
"""

__version__ = "2.0.0"
