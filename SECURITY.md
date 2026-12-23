# Security policy

Please **do not open a public issue** for a security problem.
Report it privately: repository **Security** tab → **Report a vulnerability**.
You should get an answer within 7 days.

In scope: the API (`src/docintel/api.py`), the Docker image, and anything that could leak a key or a document.

Notes for anyone running this code:
* Keys come only from the environment (`.env` is git-ignored and not in the image). Never commit them.
* `DOCINTEL_API_KEYS` must be random and at least 16 characters (`openssl rand -hex 16`); the server refuses
  short or example keys.
* Bind to `127.0.0.1` unless you put the service behind HTTPS.
* On the Gemini free tier Google may use the inputs: send only public or non-confidential contracts.
