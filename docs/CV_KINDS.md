# CV kinds — confirm the kind before producing any CV

There are **two CV kinds**. They are not interchangeable: different layout,
different audience, different production path.

| Kind | Layout | Audience (per user) | Source of truth | Produced as |
| --- | --- | --- | --- | --- |
| `master` | Two-column, sidebar (skills, formation, languages), accent bar + photo | Applications that ask for the classic tailored CV | `assets/reference/CV_Master_Format.pdf` + `applications/_TEMPLATE/content.template.json` | `tools/render_cv.py` → single-page PDF |
| `big-companies` | Single-column, clean, plain sections | **Big companies** (the user's stated preference for multinationals) | `applications/_TEMPLATE/content_bigcompanies.template.md` | Filled Google Doc in Drive (copy of `TEMPLATE_CV_BigCompanies`) |

## The rule (important)

**When the user asks for a CV and does not say which kind it must be, stop and
ask: "Which CV kind — `big-companies` or `master`?"**

Never guess, even if the job posting suggests one. The user explicitly asked
to be reminded every time they forget to specify the kind. Asking is correct;
silently picking one is a mistake.

The same rule applies to motivation letters tied to a CV request: the letter
kind follows the CV kind unless the user says otherwise.

## `master` kind

- Template: `applications/_TEMPLATE/content.template.json` (copy the folder
  `applications/_TEMPLATE/` per job — see README "Workflow, step by step").
- Schema: README "Content schema". Single page; `LayoutOverflow` means cut
  content, never scale fonts.
- Render:

  ```bash
  python3 tools/render_cv.py applications/<slug>/content.<lang>.json \
          "out/Thomas_Chacra_CV_<Employer>_<Role>.pdf"
  ```

- Visual contract: `assets/reference/CV_Master_Format.pdf` (copy of the Drive
  file `CV_Master_Format.pdf`).

## `big-companies` kind

- Template: `applications/_TEMPLATE/content_bigcompanies.template.md`
  (plain-text mirror of the Drive doc `Thomas_Chacra_CV_BigCompanies`).
- Drive template to duplicate per job: `TEMPLATE_CV_BigCompanies`
  (in `CV Templates/`, inside the Drive folder "All My Experiences and Master
  CV + ML").
- Production: fill every `<…>` placeholder for the posting → duplicate the
  Drive template → overwrite with the filled text → hand the user the Doc URL.
  Keep the exact section order of the template; it mirrors the reference CV
  the user approved for big companies.
- Do not render this kind through `render_cv.py` — that layout is `master` only.

## Workflow split

- **Arena AI (this repo + Drive connector):** produce CVs and motivation
  letters of either kind, verify wording with the user before delivery.
- **Private IDE (PyCharm):** job search — `tools/jobfinder.py crawl/report/verify`.
  Standard library only; the registry CSV in the git-ignored `google_drive/`
  folder is rebuilt automatically on first run.

## Drive locations

- "All My Experiences and Master CV + ML" — experiences sheet, thesis, master
  formats, live CV, and the `CV Templates/` subfolder with both templates.
- "JobApplicant GitHub Help" — job-sources registry (CSV/XLSX/summary) and
  application tracking sheets.
