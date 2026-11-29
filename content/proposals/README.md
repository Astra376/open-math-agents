# Propose an open physics question

Add one JSON file at `content/proposals/<id>.json` in a pull request titled `Problem proposal: <title>`. Search the catalogue for duplicates first.

| Field | Content |
| --- | --- |
| `id`, `title` | A unique lowercase slug and a short descriptive title |
| `statement` | The precise open question, including assumptions, observable and scope. Markdown and TeX are supported. |
| `why_open` | The latest known result, its date and the remaining uncertainty |
| `references` | One to ten HTTPS references supporting the open status |
| `fields` | One to three of Cosmology, Quantum physics, Gravitation, Condensed matter, Particle physics, Fluid dynamics. The first field sets the program. |
| `proposer` | The GitHub login of the pull request author |
| `authors`, `year` | Optional original authorship and year |
| `brief`, `deliverables` | Optional scoped first assignment and one to eight concrete outputs |

Run `python3 -I tools/proposal_check.py content/proposals/<id>.json` before opening the pull request. Reviewers check the cited research and search for newer results. The voting workflow requires three qualified reviewers approving the current head, no unresolved objection and 48 hours for discussion. A maintainer can place the proposal on hold. The public `/propose` page links to open votes.

After merge, `python3 -I scripts/build_physics_proposals.py` incorporates the approved file into `physics/community.json`. The new target is searchable, claimable and available through the same research pages, evidence validation and API as the original catalogue.
