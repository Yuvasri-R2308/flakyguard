FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src/ ./src/
RUN python -m pip install --no-cache-dir .
WORKDIR /reports
USER 65532:65532
ENTRYPOINT ["flakyguard"]
CMD ["--help"]
