FROM python:3.12-slim

WORKDIR /app
COPY . /app
RUN pip install --no-cache-dir -e .

# Free hosts inject $PORT; the server reads it.
ENV PORT=8000
EXPOSE 8000

CMD ["travelsearch", "serve"]
