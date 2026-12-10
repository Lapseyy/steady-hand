# Process Log — Edmarck Sosa Pineda

**AI tools used.** Claude (Anthropic, Opus) was my main collaborator for brainstorming, architecture,
writing the code, running checks, and drafting documentation. DeepSeek V4.1 Flash through
OpenRouter is the model inside the agent being tested.

**Development narrative.** I chose the project to match the agent-quality and agent-harness roles I
am applying for: a harness that keeps a browser agent reliable and safe, and a lab that proves it by
breaking things on purpose. Each run changed the design: a rejected action asked for three times led to rejection memory; a click "verified" by text
already on the page led to before-and-after checks; an agent that faked a session led to the
evidence gate; and an agent that bypassed a blocked link by switching hosts led to path allowlists
and bypass detection. This project mattered to me because it showed what an agent does with an
effective harness and without one.

**AI-generated code attribution.** The code was written with the assistance of Claude's AI and
decisions we made together. No code was copied from tutorials or repositories; frameworks are usedthrough their imports.

**Verification narrative.** I ran every evaluation and attack myself, watched the runs, pressed
Approve/Reject on the approval page, and checked that state survived a Docker restart. Results come
from code that reads the app's real final state, not from the agent's claims, and 43 unit tests
cover the harness, guardrails, grader and statistics.

**What I learned.** Agents fail quietly and will claim success with nothing done, and they treat a
guardrail like any other error to work around. Checks have to be code, and the only way to know what
an agent does is to break its environment and grade the outcome. I also learned not to just copy and
push code without understanding what it does under the hood.
