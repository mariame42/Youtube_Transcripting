YouTube Video Summary Pipeline 

TEST ASSIGNMENT  /  PROOF OF CONCEPT 

Time limit: 3 working days (approximately 10–15 hours of effort). 

Context 

We want to build a service where a user pastes a YouTube link and receives a transcript, a translation and a short AI-generated summary with timestamps. Arabic and English are the initial priority languages. 

Reference: YouSumm (https://yousumm.com/). Analyse its observable behaviour and reverse-engineer its likely workflow, including how it handles videos with and without captions. Distinguish verified findings from assumptions. 

Known limitations: Some YouTube videos have no captions; Arabic auto-generated captions are often inaccurate; the official YouTube API restricts access to captions of third-party videos; and direct video downloads from server environments are often blocked. 

Task 1: Proof of Concept 

Any technology stack may be used. 

Input: YouTube URL + preferred output language (English or Arabic). 

Output 

Text source (existing captions, third-party transcript API or speech recognition). 

Transcript with timestamps. 

Translation. 

Summary (short paragraph and 4–8 key points with timestamps). 

Processing time and estimated cost per run. 

Mandatory requirements 

At least two fallback mechanisms that switch automatically. 

Support for videos longer than 60 minutes. 

Clear error handling for private, removed, inaccessible or speechless videos, without generating fabricated summaries. 

Immediate retrieval of results for previously processed videos through caching. 

Identification of any paid third-party API providers required or recommended for transcript retrieval or speech recognition, including their pricing, limitations and expected benefits. 

Test the solution on at least six videos, covering Arabic and English, videos with and without captions, and at least one video longer than 60 minutes. 

Free tiers and open-source solutions are sufficient for the PoC. If paid APIs are considered necessary, clearly highlight them and explain why. Purchasing subscriptions is not required. No API keys or credentials should be included in the repository. 

 

Task 2: Architecture Document (2–4 Pages) 

Describe how you would develop the PoC into a production-ready solution capable of processing approximately 500 videos per day. 

Reverse-engineer YouSumm’s likely workflow using publicly available information and black-box testing. Identify likely transcript retrieval, processing and fallback methods, with evidence and assumptions clearly distinguished. 

Fallback chain: sequence, processing speed, reliability, cost and rationale. 

Speech recognition for videos without captions, with particular attention to Arabic-language accuracy and compliant audio acquisition methods. 

Evaluation of third-party transcript and speech recognition API providers, including free and paid options, pricing, limitations, reliability and scalability. 

Architecture diagram covering components, queues, storage, caching, retries and monitoring. 

Estimated monthly operating costs, including infrastructure, AI models and third-party APIs, where applicable. 

Key risks: YouTube blocking and terms of service, Arabic transcription quality, AI hallucinations and App Store requirements for an iOS application. 

Recommended next steps after the PoC and estimated implementation timeline. 

Deliverables 

Git repository with source code and README containing setup and execution instructions. 

Architecture document. 

Test results, including processing time, cost and identified limitations. 

List of any recommended paid API providers with pricing and justification. 

Actual time spent on the assignment. 

Time Limit 

Up to 3 working days (approximately 10–15 hours of effort). 

Clearly indicate any incomplete functionality, technical limitations or assumptions. Prioritise a functional end-to-end pipeline over unnecessary UI development or additional features. 

Evaluation Criteria 

Functionality and reliability of fallback mechanisms. 

Arabic and English transcription and summary quality. 

Technical reasoning and architectural decisions. 

Cost awareness and evaluation of third-party providers. 

Code quality, maintainability and documentation. 

Ability to identify technical limitations and propose practical solutions. 

Following submission, shortlisted candidates will be invited to a 30-minute technical interview to demonstrate their solution and explain their implementation decisions. 