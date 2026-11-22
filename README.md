# IMDTravel

Trabalho de Tolerância a Falhas. O IMDTravel orquestra a compra de passagens, consultando o AirlinesHub e o Exchange antes de vender o assento e creditar o bônus no Fidelity.

O `docker-compose.hub.yml` executa os quatro serviços de referência fornecidos pelo professor. A implementação da equipe usa Python e FastAPI. O Requests será usado nas chamadas aos serviços externos.

## Rodar a API Python no Windows

Com Python 3.11 ou superior, execute no PowerShell, na pasta do repositório:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn imdtravel.main:app
```

Abra <http://127.0.0.1:8000/docs> para experimentar `POST /buyTicket`. Envie `flight`, `day` e `user` como texto. Uma entrada inválida recebe HTTP `400` com `{"error":"invalid-request"}`. Uma entrada válida recebe HTTP `501` até o fluxo de compra ser implementado.

| Variável | Padrão |
|---|---|
| `AIRLINESHUB_URL` | `http://airlineshub:8080` |
| `EXCHANGE_URL` | `http://exchange:8080` |
| `FIDELITY_URL` | `http://fidelity:8080` |
| `SALES_DIR` | `data` |

O SQLite cria `data/sales.sqlite3` ao iniciar a API. `GET /health` consulta a tabela e retorna `200` com `status: ok` e `uptimeS` quando o banco está acessível. `GET /sales` retorna `[]` enquanto a tabela estiver vazia. A criação de vendas durante a compra entra na etapa 5.

O progresso da implementação e os resultados dos testes estão no [relatório do projeto](tests/README.md).

## Rodar a versão Python com Docker Compose

No PowerShell, na pasta do repositório:

```powershell
docker compose up -d --build --wait
docker compose ps
curl.exe -fsS http://127.0.0.1:8080/health
curl.exe -fsS http://127.0.0.1:8080/sales
```

Os quatro serviços devem aparecer como `healthy`. Apenas o IMDTravel publica uma porta no Windows. O SQLite fica no volume `sales-data`, montado em `/data`. `docker compose down` encerra os containers e preserva o volume.

Se a referência já estiver usando a porta `8080`, defina `$env:IMDTRAVEL_HOST_PORT = '8082'` antes de subir a versão Python e troque a porta por `8082` nas URLs acima.

Se uma rede com inspeção TLS impedir o download das dependências, forneça o certificado raiz confiável da rede como segredo de build `pip_ca` em um `docker-compose.override.yml` local.

## Rodar a referência no Windows

Abra o Docker Desktop e aguarde o motor iniciar. Na pasta do repositório, execute no PowerShell:

```powershell
docker compose -f docker-compose.hub.yml up -d --wait
docker compose -f docker-compose.hub.yml ps
curl.exe -fsS http://localhost:8080/health
```

O `ps` deve mostrar os quatro containers como `healthy`, e o `/health` deve devolver `status: ok`.

## Testar

O script usa `bash`, `curl`, `jq` e Docker Compose. No Windows, abra o **Git Bash** na pasta do repositório. Se faltar `jq`, instale pelo PowerShell com `winget install --id jqlang.jq --exact` e reabra o Git Bash.

```bash
COMPOSE_FILE=docker-compose.hub.yml bash ./testes.sh
COMPOSE_FILE=docker-compose.hub.yml bash ./testes.sh --com-falhas
```

O teste com falhas inclui os cenários normais e para temporariamente o Fidelity. A compra deve retornar HTTP `500`, consumir um assento e deixar `/sales` com a mesma quantidade de registros. A saída da execução no Windows está em [`tests/referencia-windows.txt`](tests/referencia-windows.txt).

Para encerrar os containers e manter o volume de vendas:

```powershell
docker compose -f docker-compose.hub.yml down
```
