# Resume research

Materials on resume format, content and strategy for an experienced software engineer, and
what gnfj's resume generation takes from them. Collected December 2026; commercial job sites
and resume-builder content left out. Reddit wasn't searchable with the tools used: look in
r/cscareerquestions and r/ExperiencedDevs directly.

The figures below are as the sources' summaries state them; check the originals before
relying on them.

## Research with numbers

- [Neumark, Burn & Button, age-discrimination resume study (NBER w21669 / JPE)](https://www.nber.org/papers/w21669.pdf):
  a large resume field experiment that fixes design flaws in earlier ones. After the fixes,
  much less evidence of hiring discrimination against older men than against older women.
  Related: [state laws and age discrimination](https://pmc.ncbi.nlm.nih.gov/articles/PMC7015261),
  [ageist language in job ads (w30287)](https://www.nber.org/system/files/working_papers/w30287/w30287.pdf),
  [BLS summary](https://www.bls.gov/opub/mlr/2017/beyond-bls/pdf/is-there-age-discrimination-in-hiring.pdf).
- [Kessler, Low & Sullivan, "Incentivized Resume Rating" (NBER w25800)](https://nber.org/system/files/working_papers/w25800/w25800.pdf):
  employers rated resumes whose sections were varied at random, showing what each element is
  worth to them. The sample is students, not senior engineers; the method is sound.
- [HBS & Accenture, "Hidden Workers" (2021)](https://nahr.shrm.org/sites/default/files/hiddenworkers09032021.pdf):
  about 8,700 workers and 2,275 executives surveyed. Documents applicant-tracking filters that
  rank down candidates with employment gaps of six months or more, or with criteria that don't
  match exactly. ([HBS summary](https://hbswk.hbs.edu/item/how-to-tap-the-talent-automated-hr-platforms-miss))
- [LLM self-preference in resume screening (arXiv 2509.00462)](https://arxiv.org/html/2509.00462):
  an LLM screening resumes shortlists resumes written by the same LLM 23–60% more often than
  equally qualified human-written ones.
- [Age bias in LLM job recommendations by name (ACL 2025 Findings)](https://preview.aclanthology.org/display_plenaries/2025.findings-acl.778.pdf):
  older-sounding names favored for senior roles. See also
  [Stanford coverage of the Nature study](https://news.stanford.edu/stories/2025/10/ai-llms-age-bias-older-working-women-research)
  and [University of Melbourne on ChatGPT age bias](https://pursuit.unimelb.edu.au/articles/over-45-and-looking-for-a-job-ai-thinks-you-might-be-too-old).
- [Evaluating LLMs in hiring decisions (arXiv 2507.02087)](https://arxiv.org/html/2507.02087v2):
  background on how LLM screeners behave.
- Recruiter eye-tracking (TheLadders, a job site, so discount it):
  [2012 PDF](https://www.bu.edu/com/files/2018/10/TheLadders-EyeTracking-StudyC2.pdf),
  [2018 summary](https://www.hrdive.com/news/eye-tracking-study-shows-recruiters-look-at-resumes-for-7-seconds/541582/).
  The source of "6–7 seconds". Recruiters look at titles, companies and dates first;
  multi-column, cluttered layouts did badly. 30 recruiters, lab conditions, no independent
  replication.
- interviewing.io (an interview-practice company), studies on its own data:
  [are recruiters better than a coin flip?](https://interviewing.io/blog/are-recruiters-better-than-a-coin-flip-at-judging-resumes),
  [resumes suck, here's the data](https://blog.alinelerner.com/resumes-suck-heres-the-data/).
  Recruiters did only slightly better than chance, disagreed with each other, and mostly
  skimmed for well-known company names. Small samples, not peer-reviewed.

## Discussion boards

- Hacker News:
  - [I applied to 450 positions before getting hired](https://news.ycombinator.com/item?id=45073589)
  - [The computers rejecting job applications](https://news.ycombinator.com/item?id=26063523):
    someone who built ATS systems; the ligature parsing bug ("artificial" read as "arti cial").
  - [Unemployed 2 years, 15 years' experience](https://news.ycombinator.com/item?id=50583761)
  - [Software engineer market for 45-year-olds](https://news.ycombinator.com/item?id=36808452)
  - [Over 60 = no engineering jobs?](https://news.ycombinator.com/item?id=18225080)
  - [What do you want to see in a resume?](https://news.ycombinator.com/item?id=23780236)
- Blind: [one or two pages for senior engineers](https://www.teamblind.com/post/one-page-or-two-page-resume-for-senior-engineers-7ze8jful).
  One poster's A/B test: one page beat three.

## Practitioners

- Gergely Orosz, *The Tech Resume Inside Out*:
  [the book (ByteByteGo)](https://bytebytego.com/courses/tech-resume/p0-c2-introduction),
  [summary (freeCodeCamp)](https://www.freecodecamp.org/news/how-to-write-a-developer-resume-recruiters-will-read/),
  [Tech Lead Journal podcast #15](https://techleadjournal.dev/episodes/15/). The resume's only
  job is to get a recruiter call; technologies on page one; quantified impact stands out.
- [Stack Overflow blog: advice from a hiring manager](https://stackoverflow.blog/2020/11/25/how-to-write-an-effective-developer-resume-advice-from-a-hiring-manager/)

## Ideas, and what gnfj does about them

- **No ligatures, one column**, so applicant-tracking parsers read the text right (the HN
  ligature bug; the eye-tracking layout findings). Done: the extracted text has no ligature
  characters, and the layout is one column, the contact details on one line (RenderCV's
  engineeringresumes theme).
- **Age: the last 10–15 years, no graduation years** (a common HN suggestion; Neumark finds the
  penalty smaller for men than the folklore says). Done: roles before 2010 are marked
  `detail: true` in `_Profile/cv.yaml`, which the CV draft leaves out; degrees have no dates.
  Still on the page: "20+ years" in the summary, and Rally's 2010 start (about 16 years back).
- **Employment gaps**: some screening systems filter on a gap of six months or more (Hidden
  Workers), so a gap should show contract work or projects. The resume shows the sabbatical as
  a role, with what was built.
- **The posting's own words**: recruiters search the tracking system by keyword, the skim
  looks for the posting's terms, LLM screeners score the match (one HN commenter: about 4×
  more interviews). Done: `src/gnfj/applying/rules.md` has the resume use the posting's name
  for a skill, tool or practice the sources name otherwise (the same thing only), each swap a
  stretch in the claim check. Choosing and ordering facts by the posting was there already.
  Every keyword must be true: a claimed skill shows in the interview.
- **Two versions**: one for hands-on IC roles, one for technical product roles (an HN
  suggestion). Not done; the CV's facets are what would select between them.
- **RenderCV** (open source; YAML to PDF through Typst). Compared with gnfj's reportlab
  renderer and adopted: `gnfj render-resume` renders `resume.json` with its engineeringresumes
  theme (2 pages, was 3), and the cover letter matches it.
- **LLM-written text** is favored by LLM screeners (arXiv 2509.00462); no study found of what
  human recruiters do with it. gnfj uses no LLM to write: the wording comes from the user's
  sources.
