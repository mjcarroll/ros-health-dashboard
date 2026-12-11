FROM python:3.13-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src src
COPY schema schema
COPY config.toml ./
# Editable, because the store finds schema/ relative to the source tree.
RUN pip install --no-cache-dir -e .
RUN useradd --create-home rhd
USER rhd
ENV PYTHONUNBUFFERED=1
CMD ["rhd", "serve", "--port", "8080"]
