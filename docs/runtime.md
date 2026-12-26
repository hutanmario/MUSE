# Running MUSE

The [portable search](../README.md#try-it) runs against the saved catalog. It needs no local images or inference models. For a query chosen from the index, the command reads the two stored vectors directly, compares them with the complete collection, and links results back to the museum.

## Full web application

The screenshots were captured in the original local research environment. The full application requires the following separately provisioned resources.

| Component | Purpose and configuration |
| --- | --- |
| Linux and Python | The original inference stack used Python 3.12. [Application dependencies](../requirements-app.txt) extend the portable test packages. The saved [model profile](../evaluare/muse/rulari/m02-20261021-01/profiles.json) records the source model versions. |
| PostgreSQL | Configure `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER` and `PGPASSWORD` in the process environment. Use a dedicated database with the validated MUSE collection loaded. |
| S3-compatible storage | Set `S3_ENDPOINT_URL`, `MUSE_BUCKET` and the SDK’s region and credential settings. The original implementation used Garage. |
| Catalog media | The complete application needs the original files at the relative paths in the [manifest](../date/muse/manifest.json), as well as a matching object store. The catalog publisher checks the original selection, acquisition receipts and source snapshots before writing. |
| Image and sound models | Provision the pinned OpenCLIP ViT-B-32 snapshot under `HF_HOME` and the CLAP checkpoint, processor and source manifest under `MUSE_MODEL_ROOT/clap`. The [encoder module](../muse/encoders.py) records the required revisions. |
| Private state | Provide writable `MUSE_UPLOAD_DIR` and `MUSE_AUDIO_UPLOAD_DIR` outside the public tree. Never commit user media, database exports or local credentials. |

With the catalog, models and services provisioned, start one process on the loopback interface.

```sh
python -m pip install -r requirements-app.txt
python -m uvicorn muse.app.main:app --host 127.0.0.1 --port 8893 --workers 1 --no-access-log
```

Open [MUSE](http://127.0.0.1:8893/) and check [service health](http://127.0.0.1:8893/api/health). The worker owns a PostgreSQL advisory lock. Session identifiers are designed for local use.

## Release boundary

The public release includes the app source, SQL, original image and audio scoring code, 1,500 artwork records, precomputed index, evaluation figures, font licenses and screenshots. It omits original course handouts, model weights, raw image archives, source-page snapshots, private uploads and third-party evaluation recordings.

The research project reused seminar utilities for database connections, model access, color descriptors and rank fusion. This edition provides independent adapters for these interfaces. Historical fingerprints remain in the model profile. The loader separately checks the public adapter files and verifies the original manifest and index digests, array shapes, normalization and ID order. The portable example reuses the saved vectors and does not regenerate the historical model run.
