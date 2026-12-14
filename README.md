# AURIA – Alliance University Research Intelligence & Analytics

This is a clean GitHub starter package built around the supplied `app.py` dashboard.

## Included

- `app.py` – supplied AURIA Streamlit dashboard (kept as provided)
- `requirements.txt` – Python dependencies used by the dashboard
- `.streamlit/config.toml` – AURIA maroon/gold theme
- `.gitignore` – excludes secrets, local databases, environments and generated files
- `assets/` – place the Alliance header and logo images here
- `data/` – place the SQLite database here only in a private runtime or migrate it to a managed database

## Important before deployment

The dashboard is read-only and expects this database file:

`data/auria_research.db`

The database is intentionally **not included** in this GitHub starter ZIP. Do not commit your production database, backups, API keys, passwords, or `.env` file to a public or private GitHub repository.

The dashboard optionally reads these image files:

- `assets/alliance_header.png`
- `assets/alliance_logo.png`

If the image files are absent, the app has a text fallback for the header and can continue without the logo image.

## Run locally / in a cloud development environment

```bash
python -m pip install -r requirements.txt
streamlit run app.py
```

The app will show a database-not-found message until `data/auria_research.db` is provided in the runtime. Transfer the database securely after the repository is created; do not upload it to GitHub.

## Streamlit Cloud

1. Push the extracted project files to a GitHub repository.
2. Create a Streamlit Community Cloud app from that repository, selecting `app.py` as the main file.
3. Add `ADMIN_PASSWORD` under the app's Streamlit Secrets if the admin area should be password-protected.
4. Arrange secure, persistent database access before expecting publication data to appear. Streamlit's app filesystem should not be treated as permanent database storage.

Example Streamlit secret (set in the Streamlit Cloud dashboard, not in GitHub):

```toml
ADMIN_PASSWORD = "use-a-strong-unique-password"
```

## Notes

- This package contains the supplied dashboard only. It does not yet include the previous SQLite data, API integrations, indexing workers, or scheduled jobs.
- The supplied dashboard queries existing SQLite tables. The database schema and data must match the tables expected by the app.
- Use a private repository if the source code is not intended for public release.
