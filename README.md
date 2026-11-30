# IMDTravel

Trabalho da disciplina de Tolerância a Falhas (DIMAp/UFRN). A entrega da Parte 1 está na tag `BASELINE`. A Parte 2 começa com as imagens do professor que permitem injetar falhas nas dependências.

O IMDTravel recebe o pedido de compra de uma passagem e faz quatro chamadas, sempre nesta ordem: consulta o voo no AirlinesHub (`GET /flight`), pega a taxa do dólar no Exchange (`GET /convert`), vende o assento no AirlinesHub (`POST /sell`) e credita os pontos no Fidelity (`POST /bonus`). Nós implementamos só o IMDTravel. Os outros três serviços são as imagens Docker fornecidas pelo professor.

## Equipe

- Ana Carolina Sousa
- João Victor
- Victor Emmanuel

## Linguagem e framework

O IMDTravel foi feito em **Python 3.14** e roda na imagem `python:3.14-slim`.

| Biblioteca | Para que usamos |
|---|---|
| FastAPI 0.165 | Cria as rotas e valida o pedido. Se faltar um campo, um valor vier vazio ou o JSON vier quebrado, a resposta é `400`. |
| Uvicorn 0.54 | Servidor que roda a aplicação dentro do container. |
| HTTPX 0.28.1 | Faz as chamadas assíncronas aos outros três serviços usando o tempo que resta para a compra. |
| SQLite | Guarda as vendas num arquivo dentro do volume `sales-data`, sem precisar de outro container. |

| Arquivo | O que faz |
|---|---|
| [`imdtravel/main.py`](imdtravel/main.py) | Rotas `/buyTicket`, `/sales` e `/health`, fluxo de compra e `X-Correlation-Id` |
| [`imdtravel/sales.py`](imdtravel/sales.py) | Criação da tabela e gravação das vendas no SQLite |
| [`imdtravel/logging.py`](imdtravel/logging.py) | Logs em JSON, um por linha, com `ts`, `svc`, `cid`, `event` e `ms` |
| [`imdtravel/config.py`](imdtravel/config.py) | Endereços dos outros serviços e pasta do banco |

## Como executar

É preciso ter o Docker Desktop aberto. No terminal (no Windows, usamos o Git Bash), na pasta do repositório:

```bash
docker compose up -d --build --wait
docker compose ps
curl http://localhost:8080/health
```

O `--wait` só devolve o terminal quando os quatro serviços estão `healthy`. Não há nenhum passo manual antes. Só o IMDTravel tem porta exposta, a `8080`.

Para fazer uma compra e ver o registro de vendas:

```bash
curl -i -H 'Content-Type: application/json' \
     -d '{"flight":"IMD100","day":"2026-12-01","user":"ana"}' \
     http://localhost:8080/buyTicket
curl http://localhost:8080/sales
```

| Rota | O que faz |
|---|---|
| `POST /buyTicket` | Recebe `{ flight, day, user }`. Responde `201` com `transactionId`, `flight`, `day`, `user`, `valueUSD`, `valueBRL`, `rate`, `rateAsOf` e `bonus`. Responde `400` para pedido inválido, `404` para voo ou dia fora do catálogo, `409` para voo esgotado, `504` quando o prazo da compra se esgota e `500` para outras falhas. |
| `GET /sales` | Lista as vendas gravadas, com `correlationId`, `transactionId`, voo, dia, usuário, valores e instante. |
| `GET /health` | Responde `200` com `status` e `uptimeS` quando o banco de vendas está acessível, e `503` quando não está. |

Toda resposta traz o cabeçalho `X-Correlation-Id`. Se o pedido já tiver um, o IMDTravel usa o mesmo. Se não tiver, ele gera um. Esse id vai nas quatro chamadas e aparece em cada linha de log da compra:

```bash
docker compose logs --no-log-prefix imdtravel | grep <cid>
```

| Comando | O que faz |
|---|---|
| `docker compose down` | Remove os containers e mantém as vendas no volume `sales-data`. |
| `docker compose down -v` | Remove também o volume e apaga as vendas. |

Se a porta `8080` estiver ocupada, suba com `IMDTRAVEL_HOST_PORT=8082 docker compose up -d --build --wait` e use `http://localhost:8082`.

O IMDTravel lê estas variáveis, já definidas no `docker-compose.yml`:

| Variável | Valor |
|---|---|
| `AIRLINESHUB_URL` | `http://airlineshub:8080` |
| `EXCHANGE_URL` | `http://exchange:8080` |
| `FIDELITY_URL` | `http://fidelity:8080` |
| `SALES_DIR` | `/data` |
| `PURCHASE_TIMEOUT_MS` | `5000`. Prazo total da compra em milissegundos, contado da entrada na aplicação. |
| `PURCHASE_RESPONSE_MARGIN_MS` | `250`. Margem para emitir a resposta dentro do prazo quando o processamento é interrompido. |

Se uma rede com inspeção TLS impedir o download das dependências, forneça o certificado raiz confiável da rede como segredo de build `pip_ca` em um `docker-compose.override.yml` local.

### Referência do professor

O [`docker-compose.hub.yml`](docker-compose.hub.yml) sobe os quatro serviços com as imagens do professor, inclusive o IMDTravel de referência. Usamos essa versão para comparar com a nossa. As duas usam a porta `8080`, então é preciso subir uma de cada vez.

```bash
docker compose -f docker-compose.hub.yml up -d --wait
COMPOSE_FILE=docker-compose.hub.yml bash ./testes.sh --com-falhas
docker compose -f docker-compose.hub.yml down
```

### Cenários da Parte 2

O `docker-compose.yml` usa por padrão as imagens `:parte2` do AirlinesHub, Exchange e Fidelity e compila o nosso IMDTravel em Python. As oito variáveis abaixo têm valor padrão `0`.

| Cenário | Operação | Probabilidade | Duração em segundos |
|---|---|---|---|
| `tempo` | `GET /flight` | `FAULT_FLIGHT_P` | `FAULT_FLIGHT_TTL_SEC` |
| `resposta` | `GET /convert` | `FAULT_CONVERT_P` | `FAULT_CONVERT_TTL_SEC` |
| `omissao` | `POST /sell` | `FAULT_SELL_P` | `FAULT_SELL_TTL_SEC` |
| `crash` | `POST /bonus` | `FAULT_BONUS_P` | `FAULT_BONUS_TTL_SEC` |

Com o ambiente no ar, rode o [cenário do professor](https://github.com/gibeonufrn/projeto-tolerancia/blob/c1ea3de/cenario.sh). Ele usa `bash`, `curl` e `jq` no terminal. No Windows, rode pelo Git Bash.

```bash
bash ./cenario.sh normal 0 0 1
```

A execução acima faz uma compra sem falhas e mostra o status HTTP, a duração e as contagens de assentos consumidos, vendas registradas e bônus creditados. Cada execução recria as dependências e reinicia o estoque. O SQLite do IMDTravel fica no volume `sales-data`.

As [medições da BASELINE sob as falhas da Parte 2](tests/parte2/antes/README.md) incluem os parâmetros, as 25 respostas de compra e os totais por cenário.

### Prazo total da compra (P1)

O IMDTravel usa um prazo único e um relógio monotônico desde a entrada de `POST /buyTicket`. Com os valores padrão, o processamento dispõe de até **4.750 ms**, e os **250 ms** restantes dão margem para enviar a resposta. As chamadas HTTP e a espera por bloqueios na escrita no SQLite recebem o saldo do mesmo prazo. Se ele se esgosta, o IMDTravel responde `504` com `{"error":"purchase-timeout"}` e mantém o `X-Correlation-Id`.

Rode o teste com o Docker Desktop ativo, na pasta do projeto:

```bash
python tests/parte2/prazo.py
```

O teste sobe um ambiente Compose isolado, mede a resposta HTTP com `curl` e verifica o tempo tanto nas falhas individuais quanto em combinação e com o Exchange pausado. A medição ocorre no Docker para excluir a latência entre o Windows e a rede do Docker Desktop. [Saída da execução](tests/parte2/prazo.txt)

| Propriedade | Estratégia e padrão | Código | Teste |
|---|---|---|---|
| P1 · Prazo total | Temporizador por compra, uma aplicação do [Watchdog (Hanmer, padrão 18)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch05.html). | [Middleware e chamadas HTTP](imdtravel/main.py), [espera pelo SQLite](imdtravel/sales.py) | [prazo.py](tests/parte2/prazo.py) |

## Catálogo

Usamos o catálogo padrão: 3 voos × 7 dias, de `2026-12-01` a `2026-12-07`, com 20 assentos em cada par (voo, dia).

| Voo | Preço em 2026-12-01 | Acréscimo por dia | Preço em 2026-12-07 |
|---|---|---|---|
| `IMD100` | US$ 350,50 | US$ 12,25 | US$ 424,00 |
| `IMD200` | US$ 420,50 | US$ 12,25 | US$ 494,00 |
| `IMD300` | US$ 510,50 | US$ 12,25 | US$ 584,00 |

O câmbio começa em R$ 5,50 e muda até 0,3% a cada 10 s, sempre entre 5,00 e 6,00. O `POST /sell` leva de 300 a 900 ms. Esses valores vêm das variáveis do AirlinesHub e do Exchange no `docker-compose.yml`:

| Variável | Padrão |
|---|---|
| `CATALOG_FLIGHTS` | `IMD100,IMD200,IMD300` |
| `CATALOG_BASE_PRICES` | `350.50,420.50,510.50` |
| `CATALOG_PRICE_STEP_PER_DAY` | `12.25` |
| `CATALOG_START_DATE` | `2026-12-01` |
| `CATALOG_DAYS` / `CATALOG_SEATS` | `7` / `20` |
| `SELL_MIN_MS` / `SELL_MAX_MS` | `300` / `900` |
| `EXCHANGE_INITIAL_RATE` | `5.50` |
| `EXCHANGE_TICK_S` / `EXCHANGE_MAX_STEP_PCT` | `10` / `0.3` |
| `EXCHANGE_MIN` / `EXCHANGE_MAX` | `5.00` / `6.00` |

## Testes realizados

Usamos o `testes.sh` do professor, que precisa de `bash`, `curl` e `jq`. No Windows, rodamos no Git Bash e instalamos o `jq` com `winget install --id jqlang.jq --exact`.

| Comando | O que faz |
|---|---|
| `bash ./testes.sh` | Testa o sistema que está no ar: health, compra, cálculo, pontos, correlação, erros e 25 compras ao mesmo tempo para 20 assentos. |
| `bash ./testes.sh --com-falhas` | Faz tudo isso e mais uma compra com o Fidelity parado. |
| `bash ./testes.sh --reiniciar --com-falhas` | Apaga as vendas e sobe tudo do zero antes de testar. |

| Teste | Resultado | Evidência |
|---|---|---|
| Referência do professor | 43 verificações aprovadas. Com o Fidelity parado, a compra deu `500` em 44 s. | [referencia-windows.txt](tests/referencia-windows.txt) |
| `testes.sh` na nossa versão | 40 verificações aprovadas. As 25 compras simultâneas deram 20 × `201` e 5 × `409`. | [imdtravel-python-funcional.txt](tests/imdtravel-python-funcional.txt) |
| Persistência e rastreabilidade | `/sales` continuou igual depois de reiniciar, recriar e derrubar os containers. A compra foi seguida nos logs pelo `X-Correlation-Id`. | [persistencia.txt](tests/persistencia.txt), [rastreabilidade.txt](tests/rastreabilidade.txt) |
| Fidelity fora do ar | 43 verificações aprovadas. A compra deu `500` em cerca de 5 s, o assento foi vendido e a venda não foi gravada. No fim, o AirlinesHub tinha 24 assentos vendidos e `/sales`, 22 vendas. | [imdtravel-python-com-falhas.txt](tests/imdtravel-python-com-falhas.txt), [fidelity-indisponivel.txt](tests/fidelity-indisponivel.txt) |
| IMDTravel morre depois do `/sell` | O cliente ficou sem resposta, o assento foi vendido e a venda não foi gravada. | [falha-imdtravel-apos-sell.txt](tests/falha-imdtravel-apos-sell.txt) |
| `/sell` responde `500` depois de vender | Analisado pelo código. A medição fica para a Parte 2, com a injeção de falhas do professor. | [tests/README.md](tests/README.md#o-sell-responde-500-depois-de-vender) |

O passo a passo e os números de cada teste estão no [relatório de testes](tests/README.md).
