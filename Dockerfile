FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential cmake git && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY planning_simulator/ ./planning_simulator/

RUN pip install --no-cache-dir -r planning_simulator/requirements.txt && \
    pip install --no-cache-dir pybind11 && \
    pip install --no-cache-dir -e planning_simulator/ecbs_standalone || true

WORKDIR /app/planning_simulator
EXPOSE 5000
CMD ["python", "app.py"]
