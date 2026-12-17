# Assignment - Ai engineering project

Develop a multi-agent system with an agent framework of your choice (recommended: Google Agent Development Kit, Microsoft Agent Framework).
The solution must be fully agentic.

Group work (2-3 students), or solo.

##  System requirements:

* Must have at least three different agents
* Must use a multi-agent orchestration pattern (see Lecture 4)
* Must make at least one tool call
* Cannot reuse code from assignments 2+3
* Make sure your system is executable code and runs without errors.

## API access

You can use Lehmus AI, the University's AI server (OpenAI-style /v1/responses endpoint):

* API key:  <APIKEY>
* Endpoint: https://api.lehmus-ai.oulu.fi/v1/responses

Note: This endpoints works only from the University network. Use the [University's VPN](https://www.oulu.fi/en/for-students/supporting-your-studies-and-contact-information-for-students/it-services-for-students/remote-desktops), if working remotely.

## Models available on Lehmus AI (VPN)

| Name                                                    | Type                      | API model id             |
|:--------------------------------------------------------|:--------------------------|:-------------------------|
| dots-ocr                                                | OCRText, Image → Text     | dots-ocr                 |
| embedding-modelembedding-model-sxnzy                    | EmbeddingText → Embedding | sxnzyzvwqxurdogkfxoe     |
| Gemma4 26B MoEgemma4-26b-moe-wnofi                      | ChatText, Image → Text    | wnofibsjlomanbprgbdp     |
| Gemma4 31Bgemma4-31b-jwwqb                              | ChatText, Image → Text    | jwwqblcgkizlhxjjbkcp     |
| GPT OSS 120Bgpt-oss-120b-azsyd                          | Chat—                     | azsydsttjnlbfjbgqnwd     |
| GPT OSS Safeguard 20B                                   | GuardrailText → Text      | gpt-oss-safeguard-20b    |
| Muse Glimmer 30B NVFP4nvidia-muse-glimmer-30b-nvfp4     | ChatText, Image → Text    | Muse-Glimmer-30B-NVFP4   |
| Qwen3.6-35B-A3Bqwen3-6-35b-a3b-ctrax                    | ChatText, Image → Text    | ctraxdkjuwfrlivzrhgt     |
| Qwen3.8 27Bqwen-qwen3-8-27b                             | ChatText, Image → Text    | Qwen3.8-27B              |
| Qwen3.8-Flash-Next-NVFP4nvidia-qwen3-8-flash-next-nvfp4 | ChatText, Image → Text    | Qwen3.8-Flash-Next-NVFP4 |
| rerankerreranker-pvjbl                                  | RerankerText              | pvjblnljiwsqweinzshz     |
| Whisper Large v3                                        | TranscriptionAudio → Text | whisper-large-v3         |


### Example API usage:

curl --request POST --url https://api.lehmus-ai.oulu.fi/v1/responses --header 'authorization: Bearer <APIKEY>' --header 'content-type: application/json' --data '{"model": "wnofibsjlomanbprgbdp","input": [{"role": "user","content": "What is the capital of France?"}]}'


## Returnables

Document your system and justify your design choices, using the attached report template.

Include in your submission a zip file of:

* Your code, or alternatively a link to a public GitHub repository (private GitHub repos are not accepted)
* The final report document (see `Final project report.docx`)
* The filled table documenting the agents in your system (see `AI Engineering - Agents.pptx`)


## The final report

1. Project name:
2. Provide instructions on how to run the project
    * Explain how to start your system (which script to execute, including any command line arguments, if needed).
    In your submission, include any data (or samples thereof) that is needed to execute the agentic system.
3. System purpose/primary goal
4. System boundaries (in scope/out of scope) and non-goals
    * Provide a brief description of what is in scope of your project, and what is out of scope.
    * If there are things that the system should specifically not do (non-goals), list them.
5. Top-level tasks the system must accomplish
    * Provide a bullet point list of tasks.
6. Is there a human in the loop?
    * If yes, briefly describe the role, purpose, and task of the human.
7. Success criteria
    * Write a brief evaluation plan. That is, how would you evaluate the system? What are the measurable outcomes,
    and what are your evaluation criteria?
8. If your system uses external data, list and briefly describe it here
9. Name the multi-orchestration pattern used in your system
    * Give the name of the pattern (see lecture 4). If your system uses a combination of different multiple patterns,
    briefly describe which patterns are included, and how they are combined
10. Justify your choice of multi-agent orchestration pattern
    * Briefly explain why you chose this pattern.
11. What are the safety/security concerns in your system, and how did you address them?
12. Declaration of use of AI
    * Describe what AI you used in coding and writing this final report, and how you used it. 


## Needed information about each agent

* Agent name
* Purpose / responsibility
* Inputs
* Success/Stop criteria
* Capabilities: Tools, Skills, MCP
* External Knowledge, e.g., RAG
* Memory?
* Guardrails?
