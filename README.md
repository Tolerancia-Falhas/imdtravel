# IMDTravel

Trabalho da disciplina de Tolerância a Falhas (DIMAp/UFRN). A entrega da Parte 1 está na tag `BASELINE`, e a da Parte 2, na tag `FAULT-TOLERANT`. Na Parte 2, as dependências usam as imagens do professor com injeção de falhas, e o IMDTravel passou a tolerar essas falhas.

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
| SQLite | Guarda as vendas e os bônus pendentes num arquivo dentro do volume `sales-data`, sem precisar de outro container. |

| Arquivo | O que faz |
|---|---|
| [`imdtravel/main.py`](imdtravel/main.py) | Rotas `/buyTicket`, `/sales` e `/health`, fluxo de compra, prazo total e `X-Correlation-Id` |
| [`imdtravel/exchange.py`](imdtravel/exchange.py) | Validação da taxa de câmbio e cache da última taxa válida |
| [`imdtravel/flight.py`](imdtravel/flight.py) | Validação da resposta de `GET /flight` e cache de preço por (voo, dia) |
| [`imdtravel/bonus.py`](imdtravel/bonus.py) | Entrega do bônus: tentativa na compra, worker de reenvio e reconciliação com o Fidelity |
| [`imdtravel/circuit.py`](imdtravel/circuit.py) | Disjuntor por operação |
| [`imdtravel/sales.py`](imdtravel/sales.py) | Tabelas `sales` e `bonuses` no SQLite; venda e bônus pendente gravados na mesma transação |
| [`imdtravel/logging.py`](imdtravel/logging.py) | Logs em JSON, um por linha, com `ts`, `svc`, `cid`, `event` e `ms` |
| [`imdtravel/config.py`](imdtravel/config.py) | Leitura e validação de todas as variáveis de ambiente |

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
| `POST /buyTicket` | Recebe `{ flight, day, user }`. Os códigos de resposta estão na seção [Resposta da compra](#resposta-da-compra). |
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

O IMDTravel lê estas variáveis de endereço, já definidas no `docker-compose.yml`. Os parâmetros das estratégias de tolerância estão em [Parâmetros](#parâmetros-das-estratégias).

| Variável | Valor |
|---|---|
| `AIRLINESHUB_URL` | `http://airlineshub:8080` |
| `EXCHANGE_URL` | `http://exchange:8080` |
| `FIDELITY_URL` | `http://fidelity:8080` |
| `SALES_DIR` | `/data` |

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

As [medições da BASELINE sob as falhas da Parte 2](tests/parte2/antes/README.md) incluem os parâmetros, as 25 respostas de compra e os totais por cenário. Os [mesmos cenários na versão final](tests/parte2/depois/README.md) trazem a comparação antes × depois.

## Resposta da compra

| Status | Quando | Corpo |
|---|---|---|
| `201` | O AirlinesHub confirmou a venda (`POST /sell` respondeu 201). | `transactionId`, `flight`, `day`, `user`, `valueUSD`, `valueBRL`, `rate`, `rateAsOf`, `bonus`, `degraded` e `degradations` |
| `200` | O `POST /sell` foi enviado, mas a confirmação não chegou (omissão). O IMDTravel não sabe se o assento foi vendido e não repete o pedido. | `status: "unknown"`, `flight`, `day`, `user`, os valores calculados, `message`, `degraded: true` e `degradations` |
| `400` | Pedido inválido. | `error` |
| `404` | Voo ou dia fora do catálogo. | `error: "not-found"`, `degraded`, `degradations` |
| `409` | Voo esgotado. | `error: "sold-out"`, `degraded`, `degradations` |
| `500` | Dependência indisponível sem alternativa: `flight-unavailable`, `exchange-rate-unavailable` ou `sell-unavailable`. Nesses casos o `/sell` não foi enviado, então nenhum assento foi consumido. | `error`, `degraded`, `degradations` |
| `504` | O `/flight` não respondeu a tempo e não havia preço em cache (`flight-timeout`), ou o prazo total se esgotou (`purchase-timeout`). | `error`, `degraded`, `degradations` |

`degraded` é `true` quando a compra usou alguma alternativa. `degradations` lista quais:

| Valor | Significado |
|---|---|
| `flight-price-cached` | O `GET /flight` falhou ou demorou, e o preço veio do cache do mesmo (voo, dia), com no máximo `FLIGHT_CACHE_MAX_AGE_SEC` de idade. |
| `exchange-rate-cached` | O `GET /convert` falhou ou veio inválido, e a taxa veio da última taxa válida, com no máximo `EXCHANGE_CACHE_MAX_AGE_SEC` de idade. |
| `sell-confirmation-unknown` | Omissão no `POST /sell`: resposta `200` com `status: "unknown"`. |
| `bonus-pending` | A venda foi confirmada e gravada, mas o bônus ainda não foi creditado. Ele está gravado no SQLite e é entregue, uma única vez, quando o Fidelity voltar. |

## Parâmetros das estratégias

Todos são variáveis de ambiente com valor padrão no [`docker-compose.yml`](docker-compose.yml). O [`config.py`](imdtravel/config.py) valida cada um, e um valor inválido impede o IMDTravel de subir.

| Variável | Valor | Justificativa |
|---|---|---|
| `PURCHASE_TIMEOUT_MS` | `5000` | É o limite de P1, contado da chegada da requisição. |
| `PURCHASE_RESPONSE_MARGIN_MS` | `250` | Tempo reservado para montar e enviar a resposta depois de interromper o processamento. Com ele, o `504` sai em cerca de 4,75 s ([prazo.txt](tests/parte2/prazo.txt)). |
| `EXCHANGE_RATE_MIN` / `EXCHANGE_RATE_MAX` | `5.0` / `6.0` | É a faixa de P2, igual a `EXCHANGE_MIN`/`EXCHANGE_MAX` do Exchange. |
| `EXCHANGE_CACHE_MAX_AGE_SEC` | `60` | A idade é contada a partir do `asOf` informado pelo Exchange. A taxa muda no máximo 0,3% a cada 10 s, então em 60 s a diferença para a taxa atual fica abaixo de 2%, e a taxa guardada já foi validada dentro da faixa. |
| `FLIGHT_TIMEOUT_MS` | `1500` | Limite de espera do `/flight` quando **há** preço em cache. O `/flight` normal responde em dezenas de milissegundos (73 ms na BASELINE). Desistir em 1,5 s e usar o cache deixa mais de 3 s para o resto da compra. |
| `FLIGHT_RESERVE_MS` | `1500` | Quando **não há** preço em cache, o `/flight` pode esperar até restar esse tempo no prazo, cerca de 3,25 s. A reserva cobre `/convert`, `/sell`, a gravação e o bônus, que somam até cerca de 1,1 s no cenário normal (o `/sell` leva de 300 a 900 ms). Com ela, a falha de Tempo de 3 s do cenário `tempo` não derruba as primeiras compras. |
| `FLIGHT_CACHE_MAX_AGE_SEC` | `300` | O preço de um par (voo, dia) é determinístico no AirlinesHub. A idade máxima existe para cumprir P6 e limita por quanto tempo um preço pode ser reutilizado. |
| `SELL_TIMEOUT_MS` | `2500` | O `/sell` leva de 300 a 900 ms. 2,5 s é quase três vezes o pior caso normal. Acima disso, a compra é tratada como omissão e responde `200` bem antes do prazo. |
| `BONUS_TIMEOUT_MS` | `1000` | O Fidelity responde em 2 a 50 ms nas medições. Um segundo dá folga de mais de uma ordem de grandeza e ainda cabe no prazo depois de um `/flight` lento. O limite é sempre o menor entre esse valor e o que resta do prazo. |
| `BONUS_RETRY_INTERVAL_SEC` | `2` | Intervalo do worker que reenvia os bônus pendentes. Depois que o Fidelity volta, o bônus é entregue em poucos segundos (de 2 a 4 s nos testes). |
| `CIRCUIT_FAILURE_THRESHOLD` | `3` | Falhas seguidas para abrir o disjuntor de uma operação. Uma falha isolada não bloqueia compras. Com falha persistente, o custo antes de abrir fica em 3 chamadas. Com 5, nenhuma das 5 compras dos cenários se beneficiaria. |
| `CIRCUIT_OPEN_SEC` | `5` | Tempo aberto antes de liberar uma única chamada de teste. É a escala das janelas de falha (3 a 10 s): no máximo uma chamada a cada 5 s contra a dependência que falha, e volta em até 5 s depois que ela se recupera. |

## Rastreabilidade

As estratégias seguem o catálogo de *Patterns for Fault Tolerant Software* (Hanmer, 2007). O número é o do padrão no livro.

| Falha tolerada | Estratégia adotada (padrão do catálogo) | Onde está no código | Teste que demonstra |
|---|---|---|---|
| **P1** · Prazo total | Um prazo único por compra, num relógio monotônico, e cada chamada recebe só o saldo desse prazo: [Watchdog (18)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch05.html). Os limites por chamada (`FLIGHT_TIMEOUT_MS`, `SELL_TIMEOUT_MS`, `BONUS_TIMEOUT_MS`) e a reserva do `/flight` sem cache ficam sempre dentro desse saldo. | `RequestMiddleware`, `call_dependency` e `resolve_flight_price` em [`main.py`](imdtravel/main.py); `SalesStore.record` em [`sales.py`](imdtravel/sales.py) | [`prazo.py`](tests/parte2/prazo.py): 9 casos, inclusive as quatro falhas juntas e o Exchange pausado ([saída](tests/parte2/prazo.txt)) |
| **P2** · Nenhum valor inválido | A taxa é validada antes de qualquer uso: numérica, finita, dentro de [5,0; 6,0] e com `asOf` ISO-8601 com fuso. É o [Complete Parameter Checking (14)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch05.html). A taxa inválida é descartada antes do cálculo e nunca chega ao `/sell`, à resposta nem ao `/sales`: [Error Containment Barrier (13)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch05.html). | `validate_exchange_payload` em [`exchange.py`](imdtravel/exchange.py); `resolve_exchange_quote` em [`main.py`](imdtravel/main.py) | [`test_exchange_unit.py`](tests/parte2/test_exchange_unit.py), [`cambio.py`](tests/parte2/cambio.py) ([saída](tests/parte2/cambio.txt)), cenário [`resposta`](tests/parte2/depois/resposta.txt) |
| **P3** · No máximo um assento por compra | O `POST /sell` é enviado uma única vez e nunca é repetido, nem depois de uma omissão: [Limit Retries (35)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch06.html), com limite zero. Com o disjuntor do `/sell` aberto, nem a primeira tentativa é enviada. | `execute_sell` em [`main.py`](imdtravel/main.py) | [`test_sell_omission_unit.py`](tests/parte2/test_sell_omission_unit.py), [`omissao.py`](tests/parte2/omissao.py) ([saída](tests/parte2/omissao.txt)), [`circuito.py`](tests/parte2/circuito.py), cenário [`omissao`](tests/parte2/depois/omissao.txt) |
| **P4** · Resposta honesta | `201` só depois da confirmação do AirlinesHub: [Acknowledgement (17)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch05.html). Sem a confirmação, a resposta é `200` com `status: "unknown"`. Toda compra concluída com alternativa é marcada com `degraded` e `degradations`: [Marked Data (56)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch07.html). | `execute_sell`, `BuyTicketUncertainResponse` e `_purchase_error_response` em [`main.py`](imdtravel/main.py) | [`test_sell_omission_unit.py`](tests/parte2/test_sell_omission_unit.py), [`omissao.py`](tests/parte2/omissao.py) |
| **P5** · O Fidelity não é essencial | A venda e o bônus pendente são gravados na mesma transação SQLite: [Checkpoint (37)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch06.html). A compra tenta creditar uma vez. Se falhar, responde `201` com `bonus-pending`, e um worker conclui a entrega depois que o Fidelity volta, inclusive após um reinício: [Deferrable Work (43)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch07.html) e [Roll-Forward (33)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch06.html). Antes de reenviar uma tentativa de resultado incerto, o worker confere o `GET /points` duas vezes, em ciclos diferentes, para creditar exatamente uma vez: [Correcting Audits (2)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch04.html). | `SalesStore.record` e tabela `bonuses` em [`sales.py`](imdtravel/sales.py); `BonusDispatcher` em [`bonus.py`](imdtravel/bonus.py); `finalize_confirmed_sale` e `deliver_bonus_inline` em [`main.py`](imdtravel/main.py) | [`test_bonus_unit.py`](tests/parte2/test_bonus_unit.py), [`bonus.py`](tests/parte2/bonus.py) ([saída](tests/parte2/bonus.txt)), cenário [`crash`](tests/parte2/depois/crash.txt) |
| **P6** · Compra possível sob Tempo e Resposta | O último preço válido de cada (voo, dia) e a última taxa válida ficam guardados e são usados quando a dependência falha, dentro da idade máxima declarada: [Checkpoint (37)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch06.html). O limite de espera do `/flight` vem do tempo medido da dependência e depende de haver cache: [Realistic Threshold (19)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch05.html). | `FlightPriceCache` em [`flight.py`](imdtravel/flight.py); `ExchangeRateCache` em [`exchange.py`](imdtravel/exchange.py); `resolve_flight_price` e `resolve_exchange_quote` em [`main.py`](imdtravel/main.py) | [`test_flight_unit.py`](tests/parte2/test_flight_unit.py), [`test_exchange_unit.py`](tests/parte2/test_exchange_unit.py), [`voo.py`](tests/parte2/voo.py) ([saída](tests/parte2/voo.txt)), [`cambio.py`](tests/parte2/cambio.py), cenário [`tempo`](tests/parte2/depois/tempo.txt) |
| **P7** · Falha rápida e volta sozinha | Um disjuntor por operação (`/flight`, `/convert`, `/sell`, `/bonus`). Depois de 3 falhas seguidas, ele abre e a compra responde na hora, sem chamar a dependência. Depois de 5 s, libera uma única chamada de teste, que fecha o disjuntor se der certo. A falha fica isolada na operação: [Error Containment Barrier (13)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch05.html). As chamadas contra a dependência que falha são cortadas: [Limit Retries (35)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch06.html). O limiar e o intervalo vêm dos tempos medidos: [Realistic Threshold (19)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch05.html). | [`circuit.py`](imdtravel/circuit.py); `resolve_flight_price`, `resolve_exchange_quote` e `execute_sell` em [`main.py`](imdtravel/main.py); `BonusDispatcher.deliver` em [`bonus.py`](imdtravel/bonus.py) | [`test_circuit_unit.py`](tests/parte2/test_circuit_unit.py), [`circuito.py`](tests/parte2/circuito.py) ([saída](tests/parte2/circuito.txt)) |

## Como rodar os testes da Parte 2

É preciso ter o Docker Desktop aberto e Python 3 no computador. Os scripts usam só a biblioteca padrão. Cada script de integração sobe um projeto Compose próprio, com volume próprio, e o remove no fim, então não interfere no ambiente que estiver no ar.

**Testes unitários**, dentro da imagem do IMDTravel ([saída](tests/parte2/unitarios.txt)):

```bash
docker compose build imdtravel
docker compose run --rm --no-deps -v "$(pwd)/tests:/app/tests:ro" imdtravel \
    python -m unittest discover -v -s tests/parte2 -p "test_*.py"
```

No Git Bash do Windows, use `MSYS_NO_PATHCONV=1 docker compose run ...` e `$(pwd -W)` no lugar de `$(pwd)`.

**Testes de integração**, com as imagens `:parte2` do professor:

| Comando | Propriedades | O que verifica | Saída |
|---|---|---|---|
| `python tests/parte2/prazo.py` | P1 | Uma compra por tipo de falha, duas combinações, o Exchange pausado e as quatro falhas juntas: todas respondem em até 5 s. | [prazo.txt](tests/parte2/prazo.txt) |
| `python tests/parte2/cambio.py` | P2, P6 | Taxa inválida nunca é usada; usa a taxa em cache dentro da idade máxima; recusa sem cache ou com cache vencido. | [cambio.txt](tests/parte2/cambio.txt) |
| `python tests/parte2/voo.py` | P1, P6 | `/flight` lento com cache usa o cache; cache vale só para o mesmo (voo, dia); cache vencido é recusado; sem cache, a compra espera o `/flight` dentro do prazo. | [voo.txt](tests/parte2/voo.txt) |
| `python tests/parte2/omissao.py` | P3, P4 | Compra normal com `degraded: false`; compras com câmbio ou voo em cache marcadas em `degradations`; `409` para voo esgotado; omissão no `/sell`: `200` com `status: "unknown"`, no máximo um assento por compra, nenhuma venda nem bônus. | [omissao.txt](tests/parte2/omissao.txt) |
| `python tests/parte2/bonus.py` | P5 | Fidelity fora: `201` com `bonus-pending`, pendência mantida após reiniciar o IMDTravel e um crédito por compra depois da volta. Fidelity pausado: tentativa incerta reconciliada com um crédito. | [bonus.txt](tests/parte2/bonus.txt) |
| `python tests/parte2/circuito.py` | P7 | Omissão, taxa inválida e Fidelity fora de forma persistente: respostas rápidas depois de 3 falhas, menos chamadas à dependência e volta sem reiniciar. | [circuito.txt](tests/parte2/circuito.txt) |

**Regressão da Parte 1**, com o sistema no ar: `bash ./testes.sh --com-falhas` ([saída](tests/parte2/regressao-parte1.txt)). As duas verificações da seção 7 falham de propósito. Elas esperam o comportamento da BASELINE, `500` sem venda gravada, e a versão final responde `201` e grava a venda (P5).

**Cenários do professor**, com os mesmos parâmetros da BASELINE: os comandos e a comparação estão em [tests/parte2/depois/README.md](tests/parte2/depois/README.md).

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
