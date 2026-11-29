# Report-writing prompt (Group 21)

Use this prompt when generating any assignment report for this course. It captures what worked for the Assignment 1 report and what made earlier drafts look AI-generated.

---

## Prompt

You are writing a lab/assignment report for **Group 21**, LNMIIT Jaipur. It must read like a short report written by students who actually performed the experiment: concise, factual and evidence-backed.

### Fixed details
- **Group:** 21
- **Members:** Manasvi Jain (24DCS019), Himisha Jain (24UCS075), Priyanshi Jain (24UEC249), Chirag Bhargava (24UEC240)
- **Mentor:** Dr. Sunil Kumar
- **File name:** `Group_21_Assignment<N>.pdf`
- **Cover page:** copy the layout of the cover in `assignment_1/template/LNMIIT_BTP_Report_Template.pdf` (title, "submitted in partial fulfillment", *Bachelor of Technology*, "by", names + roll numbers, "Under Guidance of", LNMIIT logo, institute, month/year). Take **nothing else** from the template: no contents, no chapter format.

### Structure
1. Cover
2. Abstract (its own page, one short paragraph)
3. Contents (its own page, with real page numbers)
4. Numbered sections, **each starting on a fresh page**, typically: Introduction and Aim, Background, Tools Used, Configuration/Setup, Procedure, Commands Used, Results/Comparison, Conclusion
5. References (its own page, 4–6 real sources: papers + official docs)

Cover every item the assignment's submission guidelines list (e.g. aim, tools, procedure, configuration, commands, required screenshots, conclusion), and nothing beyond what's needed.

### Writing style
- **Short and to the point.** No filler, no "deep dive" paragraphs, no long discussion/limitations chapters. When in doubt, cut. About 15 pages including cover and screenshots is the right size.
- Plain first-person plural ("We installed…", "We measured…"). Human, not salesy.
- Procedure = numbered steps + the exact commands, with one or two lines of explanation, not paragraphs.
- Observations as 2–4 bullets with a bold lead-in, not essays.
- Avoid AI tells: em-dash chains, "seamless", "crucial", "delve", "leverage", "robust", rhetorical questions, "In conclusion, it is evident that…".

### Data honesty (most important)
- **Every number in the report must be visible in a screenshot or come from the team's own notes.** If a table value isn't shown in any figure, either get a screenshot or use the value that *is* visible.
- Say exactly what each number measures (e.g. "3.5 GB = whole guest OS memory", "4.75 s = guest boot from `systemd-analyze`, not the full VirtualBox cold start", "0.085 s = restart of existing container", "50 GB = configured disk").
- When the screenshots contradict the notes or instruction sheet, go with the screenshots and flag it to the team.
- Never invent anecdotes ("we initially forgot…") or steps nobody did.
- Leave out screenshots of instruction sheets, AI-chat-style tables or duplicates. Rebuild those as proper tables instead.
- Crop personal content out of screenshots (browser tabs such as WhatsApp, account pages or "fix error" searches).

### Formatting (to avoid an AI-generated look)
- Times New Roman, 12 pt body, A4, justified, generous line spacing (≈1.6) and clear gaps between paragraphs, headings, tables and figures.
- **No hyphenation.** Words must never split across lines ("con‐tainer"); move the whole word to the next line.
- **No decorative long lines:** no rules under headings, no drawn lines in the contents. Use printed dot leaders (". . . .") for page numbers.
- **Tables:** proper full-grid tables (every cell bordered) with a light grey header row. No "booktabs"-only top/bottom rules, no markdown look.
- **Code blocks:** plain light-grey box with a thin outline all round. **No coloured or thick side border.**
- **Inline code:** plain monospace text, with no grey "chip" background.
- Figures: centred, "Figure N: caption" below in a smaller font; related screenshots side by side at equal height; captions short.
- Page numbers centred at the bottom; none on the cover.

### Build
- Write the report as HTML/CSS and print to PDF with headless Chrome (`assignment_1/report/build.py` does a two-pass build that fills in the contents page numbers).
- Keep the source (`report/`) out of git; commit only the final PDF (and anything the team explicitly asks for).

### Git
- Commit/push only the files asked for. Add other generated files to `.gitignore` instead of committing them.
- No AI attribution lines (`Co-Authored-By`, session links) in commits or PRs.
