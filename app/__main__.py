"""Atalho para executar a aplicação: `python -m app`.

Escuta somente em 127.0.0.1 (acesso apenas da própria máquina).
"""
import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "app.main:app",
        host="127.0.0.1",
        port=8000,
        server_header=False,  # não revela a versão do servidor
        reload=False,
    )
