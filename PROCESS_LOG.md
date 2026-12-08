# Process Log — Edmarck Sosa Pineda

**AI tools used.** Claude (Anthropic, Opus) was my main collaborator for brainstorming, architecture,
writing of the code, running checks, and drafting documentation. DeepSeek V4.1 Flash through
OpenRouter is the model inside the agent being tested.

**Development narrative.** I chose the project to match the agent-quality and agent-harness roles I
am applying for. I wanted to test a harness that keeps a browser agent reliable and safe, and a lab that proves it by
breaking things on purpose. I built it locally and a docker sandboxed todo app, the agent, the
executor and guardrails, then the evaluation and attack suites, then Docker. Each real run changed
the design where a rejected action asked for three times led to rejection memory and a click "verified" by
text that was already on the page led to before and after checks. An agent that faked a whole session led to the evidence gate, 
and an agent that bypassed a blocked link by switching hosts led to path allowlists and bypass detection. 
This project is especially meaningful to me because it let me see what an AI agent does with an effective harness and without one. 


**AI-generated code attribution.** Code was written with the assistance of Claude from design decisions we
made together. No code was copied from tutorials or repositories; frameworks are used through their
imports.

**Verification narrative.** I ran every evaluation and attack myself, watched the runs, pressed
Approve/Reject on the approval page, and checked that state survived a Docker restart. Results come
from code that reads the app's real final state, not from the agent's own claims. As well as 43 unit tests
cover the harness, guardrails, grader and statistics.

**What I learned.** I learned that Agents fail quietly and lie if they need to. They can claim success with nothing done, and they treat
a guardrail like any other error to work around. Checks have to be code, and the only way to know
what an agent does is to break its environment and grade the outcome. One should not simply just copy and push without ackowleding 
what is being done under the hood. 
