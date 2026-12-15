FROM python:3.11-slim
RUN pip install --no-cache-dir matplotlib==3.10.8 && useradd --uid 10001 --create-home sandbox
ENV MPLCONFIGDIR=/tmp/matplotlib MPLBACKEND=Agg PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
WORKDIR /input
ENTRYPOINT ["python", "-B", "/input/script.py"]
