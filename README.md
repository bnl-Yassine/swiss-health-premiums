# Project update – Group Y (DSMfM 2026)

Swiss basic health insurance premiums, costs and insurer behaviour: a market baseline for Geneva's Béluga project.
Structure based on the course template (https://github.com/Elwin-Freudiger/project-template).

## 1. Get the raw data (`data/raw`, never modified)

```
python src/download.py
```

The script downloads every missing file from its official address (FOPH open data, swisstopo boundaries via
GitHub) and writes `data/SOURCES.csv` with the URL, size, SHA-256 checksum and date of each file. It never
overwrites a file already in `data/raw`.

Six files come from the FOPH health insurance dashboard, which has no direct links. Download them by hand from
https://kvd.bag.admin.ch and put them in `data/raw`: `insured-insurer.zip`, `premium-reserves.zip`,
`insured-insurance_model.zip`, `cost_monitoring-gross_benefit-yearly.zip`, `premium-expenses_per_person.zip`,
`insurer-changes.zip`. The script tells you which ones are missing.

In Google Colab, `notebooks/Colab_rendu_update.ipynb` links the files kept on Drive, runs the script and renders
the report.

## 2. Install and render

```
conda create -n dsmfm_project python
conda activate dsmfm_project
python -m pip install -r requirements.txt
quarto render report/report.qmd
```

The output is `report/update_Y.html` (self-contained, code folded) – the file to upload on Moodle.
The first render takes 2-4 minutes (the premium panel and the variance decomposition are cached in
`data/processed`); later renders take about 30 seconds.

## 3. Structure

```
data/raw/            original public data (not modified, not committed)
data/SOURCES.csv     where each raw file comes from, with its checksum
data/processed/      caches created by the code
report/report.qmd    main file (YAML, setup, appendices)
report/sections/     _introduction, _data, _eda, _analysis, _conclusion
report/references.bib
report/quarto_runtime.py   locates the project root
src/download.py      download of the raw data and manifest data/SOURCES.csv
src/primes.py        data loading, harmonisation, indicators and models
notebooks/           Colab notebook that renders the report
```
