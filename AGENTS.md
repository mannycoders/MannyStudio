# Manny Studio

Manny Studio is a personal autonomous AI video production application for Windows and macOS. It should automate short videos, animated series and movies with minimal human intervention and a simple localhost dashboard.

## Architecture and cost

- Use a hybrid local and cloud architecture. Prefer lightweight local AI agents for research, scripting, planning and orchestration, and cloud AI for computationally expensive image and video generation.
- Prefer free and open-source tools. Use existing ChatGPT Go, Claude Free and Gemini Pro access only through supported integrations. Use Playwright only where the provider permits automation. Verify provider support and cost before integrating.
- Keep additional subscription and API expenditure at zero. Never initiate paid operations or automatically switch to a paid fallback.
- Persist task queues and automatically pause and resume work when provider quotas renew.
- Maintain a localhost admin console backed by SQLite. Persist system parameters, provider configuration, projects, workflows, and their execution state in the database. Encrypt API credentials and keep the encryption key outside the database and source control.

## Development

- Prefer Python 3.12, LangGraph, Ollama, FastAPI, SQLite and FFmpeg. Add tools as their phases require them.
- Keep the architecture lightweight. Avoid unnecessary dependencies, formal testing frameworks and audit systems.
- Use cross-platform paths and commands. Keep project-specific files in this workspace wherever possible. Never access or modify unrelated projects.
- Ask questions only when absolutely necessary. Build incrementally. Phase 1 establishes the project structure, isolated Python environment and a verified local application launch. Defer heavy AI model installation.
