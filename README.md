<h1 align="center">MUSE</h1>

<p align="center">
  <strong>Turn a photo, a phrase or a sound into a personal exhibition of six to eight artworks.</strong>
</p>

<p align="center">
  <img alt="Python 3" src="https://img.shields.io/badge/Python-3-3776AB?style=flat-square&amp;logo=python&amp;logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-Python-009688?style=flat-square&amp;logo=fastapi&amp;logoColor=white">
  <img alt="PostgreSQL Catalog" src="https://img.shields.io/badge/PostgreSQL-Catalog-336791?style=flat-square&amp;logo=postgresql&amp;logoColor=white">
  <img alt="CLIP Images" src="https://img.shields.io/badge/CLIP-Images-9C2560?style=flat-square">
  <img alt="CLAP Audio" src="https://img.shields.io/badge/CLAP-Audio-4F367E?style=flat-square">
</p>

<p align="center">
  <a href="#try-it">Try it</a> ·
  <a href="#product-tour">Product tour</a> ·
  <a href="#how-retrieval-works">How retrieval works</a> ·
  <a href="#evaluation">Evaluation</a> ·
  <a href="#project-guide">Project guide</a>
</p>

![MUSE home screen with featured art from the Cleveland Museum of Art and three ways to start a search](docs/images/desktop_home.png)

## Try it

Take Monet’s [Water Lilies (Agapanthus)](https://clevelandart.org/art/1960.81). Should the next painting echo its subject or its colors? The same query produces two different first matches when you change the palette weight.

| Query setting | First match in the saved index | Subject score | Palette score |
| --- | --- | ---: | ---: |
| Subject · `α = 0` | [Canal in Autumn (Gisors)](https://clevelandart.org/art/2011.73) | 0.857 | 0.171 |
| Palette · `α = 1` | [Blessing of a Yacht on the Belon River](https://clevelandart.org/art/2020.110) | 0.787 | 0.462 |

Run both searches from the repository root with Python 3.12 or newer. The example uses the original scoring code and the saved collection index. Once NumPy and Pillow are installed, it works offline on a CPU without database credentials or model downloads.

```sh
python -m pip install -r requirements-demo.txt
python demo.py --artwork cma:136510 --alpha 0 --top 5
python demo.py --artwork cma:136510 --alpha 1 --top 5
```

Try another returned ID as the next query. The [demo](demo.py) excludes the query artwork itself and prints the component scores and museum links.

## Product tour

The complete Romanian-language application supports photo crops, text, sound excerpts and catalog filters. Visitors can pin a favorite, replace a single item, adjust diversity and export a poster or JSON file.

<table>
<tr>
<td width="50%"><img src="docs/images/desktop_audio_comparison.png" alt="MUSE compares two searches using different sound excerpts"></td>
<td width="50%"><img src="docs/images/desktop_exhibition.png" alt="Exhibition editor showing the chosen works and controls"></td>
</tr>
<tr><td><strong>Compare searches</strong><br>Inspect the ranking side by side after a sound change.</td><td><strong>Curate an exhibition</strong><br>Keep the works you like and vary the rest.</td></tr>
</table>

![Full-screen MUSE gallery focused on a single artwork with a thumbnail filmstrip](docs/images/desktop_gallery.png)

<details>
<summary><strong>Mobile editor, restored session and exported poster</strong></summary>
<p align="center"><img src="docs/images/exhibition_390.png" width="210" alt="Phone layout of the exhibition editor"> <img src="docs/images/browser_after_restart.png" width="560" alt="Restored gallery after a restart"></p>
<img src="docs/images/poster_real.png" alt="MUSE export featuring six works, artists and museum credits">
</details>

## How retrieval works

```mermaid
flowchart LR
  A[Photo or crop] --> B[CLIP and HSV]
  C[Text] --> D[CLIP text]
  E[Audio excerpt] --> F[CLAP descriptions]
  F --> G[Paired visual phrases]
  G --> D
  B --> H[Exact ranking]
  D --> H
  I[Filtered catalog] --> H
  H --> J[Diversity and pinned works]
  J --> K[Gallery and export]
```

**Subject and palette.** Each artwork has a 512-dimensional CLIP vector and a 128-bin HSV histogram. MUSE calculates both similarities across the full eligible set. A slider controls how much color influences the result.

```text
subject = (1 + cosine_similarity) / 2
palette = 1 - L1_distance / 2
visual  = (1 - α) × subject + α × palette
```

**Sound.** CLAP matches an excerpt to sound descriptions. The three strongest descriptions supply weights for their paired visual phrases, encoded in CLIP space. This [text bridge](muse/audio_visual_bank.json) keeps the model spaces separate and lets the interface show which phrases influenced a match.

**Curation.** The [exhibition selector](muse/app/exhibitions.py) balances relevance against similarity to already selected works. It also accounts for repeated known artists. Pins retain their slots when the selection changes. PostgreSQL holds session and revision state, while an S3-compatible store holds the catalog media.

## Evaluation

![Precision at ten and pooled mean average precision across palette weights for subject and color judgments](docs/evaluation/a3.png)

On the ten-photo subject evaluation, the CLIP-only setting placed **52% relevant works in the first ten positions** on average. Its pooled mean average precision was 0.6983. When the same rankings were assessed for palette similarity, an even mix scored 53% precision at ten. The palette result is exploratory because it uses the same queries and a different relevance criterion.

<details>
<summary><strong>Failure cases and sound evaluation</strong></summary>

The ten deliberately selected hard cases show how color can favor a different subject. This diagnostic sample is separate from the main photo evaluation.

![Subject precision across the ten selected hard cases](docs/evaluation/b3.png)

In the eight-excerpt comparison, the mean compatibility score was 0.675 both with and without the matching sound. This small experiment did not establish a general gain from adding audio.

![Audio comparison across matching, permuted and absent sound, plus a separate five-second test](docs/evaluation/audio.png)
</details>

## Project guide

| Area | Entry points |
| --- | --- |
| Collection and provenance | [Catalog importer](muse/catalog/import_cma.py) · [SQL schema](muse/catalog/schema.sql) · [Manifest](date/muse/manifest.json) |
| Retrieval | [Encoders](muse/encoders.py) · [Index checks](muse/app/index.py) · [Ranking engine](muse/app/engine.py) |
| Application | [FastAPI routes](muse/app/main.py) · [Web client](muse/app/static/) · [Poster renderer](muse/app/presentation.py) |
| Reproduction | [Full application requirements](docs/runtime.md) · [Index receipt](date/muse-index/index.json) |

```sh
python -m pip install -r requirements-test.txt
python -m unittest discover
```

The tests cover score arithmetic, cross-model separation, audio boundaries, image validation, catalog rights, exhibition edits and the portable search. The full web application shown in the screenshots requires additional infrastructure and assets described in the [runtime notes](docs/runtime.md).

Artworks come from the [Cleveland Museum of Art Open Access collection](https://www.clevelandart.org/open-access). All 1,500 selected records carry a CC0 image designation. The manifest preserves artist, credit, source and rights fields. The [local fonts](muse/app/static/fonts/) retain their individual SIL Open Font Licenses.
