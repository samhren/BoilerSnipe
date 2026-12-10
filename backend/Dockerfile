# Use python 3.10-slim to match our project version
FROM python:3.10-slim

# Ensure Python logs are streamed to stdout/stderr immediately
ENV PYTHONUNBUFFERED=1

# 1. System dependencies. build-essential and libpq-dev cover Python packages
# that compile native extensions. Everything talks to Purdue over plain HTTP
# (Banner 9's JSON class search), so no browser is needed.
RUN apt-get update && apt-get install -y \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# 2. Set working directory
WORKDIR /app

# 3. Copy requirements first to leverage Docker cache
COPY requirements.txt .

# 4. Install Python dependencies
RUN pip install --no-cache-dir -r requirements.txt

# 5. Copy the rest of the application
COPY . .

# 6. Copy and executable permission for entrypoint
COPY entrypoint.sh .
RUN chmod +x entrypoint.sh

# 7. Expose port for internal networking
EXPOSE 8080

# 8. Run the entrypoint script
CMD ["./entrypoint.sh"]
