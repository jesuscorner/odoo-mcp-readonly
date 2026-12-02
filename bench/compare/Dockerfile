# One image per server under comparison, each pinned to an exact version.
# Built by bench/compare/run.sh; nothing here is used by the package itself.
FROM python:3.12-slim AS base
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONUNBUFFERED=1
RUN useradd --create-home --uid 10001 mcp
WORKDIR /home/mcp

FROM base AS readonly
COPY dist/ /tmp/dist/
RUN pip install /tmp/dist/odoo_mcp_readonly-0.2.0-py3-none-any.whl
USER mcp
ENTRYPOINT ["odoo-mcp-readonly"]

FROM base AS ivnvxd
RUN pip install "mcp-server-odoo==0.9.0"
USER mcp
ENTRYPOINT ["mcp-server-odoo"]

FROM base AS erpipe
RUN pip install "odoo-mcp==1.3.0"
USER mcp
ENTRYPOINT ["odoo-mcp"]

FROM base AS pantalytics
RUN apt-get update && apt-get install -y --no-install-recommends git \
 && pip install "mcp-server-odoo @ git+https://github.com/pantalytics/odoo-mcp-pro.git@a7cbf847b6d18f2fd997e3fd470d1e1bae4a093e"
USER mcp
ENTRYPOINT ["python", "-m", "mcp_server_odoo"]
