# IMDTravel

## Entrega final

**[Assistir à apresentação no YouTube](https://www.youtube.com/watch?v=cNSD7N4E2oI)** · **[Abrir o Relatório Final (PDF)](Relat%C3%B3rio%20Final.pdf)**

[Evidências da demonstração](evidencias/README.md#demonstração-gravada) · [Links da entrega](Apresentacao.md)

Este é o IMDTravel, o serviço de compra de passagens que desenvolvemos no projeto da disciplina de Tolerância a Falhas (DIMAp/UFRN). A versão da Parte 1 está na tag `BASELINE` e a da Parte 2 na tag `FAULT-TOLERANT`.

Para cada pedido de compra, o IMDTravel faz quatro chamadas, sempre na mesma ordem: consulta o voo no AirlinesHub (`GET /flight`), busca a taxa do dólar no Exchange (`GET /convert`), vende o assento no AirlinesHub (`POST /sell`) e credita os pontos no Fidelity (`POST /bonus`). Nós implementamos só o IMDTravel. Os outros três serviços são as imagens Docker fornecidas pelo professor.

Na Parte 2, as dependências usam as imagens do professor com injeção de falhas, e o IMDTravel passou a tolerar essas falhas. Antes de mudar o código, medimos o que acontecia com a versão da Parte 1.

## Equipe

- Ana Carolina Sousa
- João Victor
- Victor Emmanuel

## Tecnologias

Escrevemos o IMDTravel em Python 3.14, na imagem `python:3.14-slim`, com estas bibliotecas:

- FastAPI 0.165, para as rotas e para validar o pedido. Se faltar algum campo, vier valor vazio ou o JSON estiver quebrado, a resposta é `400`.
- Uvicorn 0.54, o servidor que roda a aplicação no container.
- HTTPX 0.28.1, para chamar as dependências de forma assíncrona. Cada chamada recebe só o tempo que ainda sobra para a compra.
- SQLite, para guardar as vendas e os bônus pendentes. O arquivo fica no volume `sales-data`, então não foi preciso mais nenhum container.

O código está dividido assim:

| Arquivo | Conteúdo |
|---|---|
| [`imdtravel/main.py`](imdtravel/main.py) | Rotas `/buyTicket`, `/sales` e `/health`, o fluxo da compra, o prazo total e o `X-Correlation-Id` |
| [`imdtravel/exchange.py`](imdtravel/exchange.py) | Validação da taxa de câmbio e cache da última taxa válida |
| [`imdtravel/flight.py`](imdtravel/flight.py) | Validação da resposta do `GET /flight` e cache de preço por (voo, dia) |
| [`imdtravel/bonus.py`](imdtravel/bonus.py) | Entrega do bônus: tentativa durante a compra, worker de reenvio e conferência no Fidelity |
| [`imdtravel/circuit.py`](imdtravel/circuit.py) | Disjuntor de cada operação |
| [`imdtravel/sales.py`](imdtravel/sales.py) | Tabelas `sales` e `bonuses` no SQLite, com a venda e o bônus pendente gravados na mesma transação |
| [`imdtravel/logging.py`](imdtravel/logging.py) | Logs em JSON, uma linha por evento, com `ts`, `svc`, `cid`, `event` e `ms` |
| [`imdtravel/config.py`](imdtravel/config.py) | Leitura e validação das variáveis de ambiente |

## Como subir

Precisa do Docker Desktop aberto. No terminal, na pasta do repositório (no Windows usamos o Git Bash):

```bash
docker compose up -d --build --wait
docker compose ps
curl http://localhost:8080/health
```

O `--wait` só libera o terminal quando os quatro serviços ficam `healthy`, e não tem nenhum passo manual antes. Só o IMDTravel expõe porta, a `8080`. Se ela estiver ocupada, suba com `IMDTRAVEL_HOST_PORT=8082 docker compose up -d --build --wait` e use `http://localhost:8082`.

Para fazer uma compra e ver as vendas registradas:

```bash
curl -i -H 'Content-Type: application/json' \
     -d '{"flight":"IMD100","day":"2026-12-01","user":"ana"}' \
     http://localhost:8080/buyTicket
curl http://localhost:8080/sales
```

| Rota | O que faz |
|---|---|
| `POST /buyTicket` | Recebe `{ flight, day, user }`. As respostas possíveis estão em [Resposta da compra](#resposta-da-compra). |
| `GET /sales` | Lista as vendas gravadas, com `correlationId`, `transactionId`, voo, dia, usuário, valores e instante. |
| `GET /health` | Responde `200` com `status` e `uptimeS` quando o banco de vendas está acessível, e `503` quando não está. |

Toda resposta volta com o cabeçalho `X-Correlation-Id`. Se o pedido já trouxer um, o IMDTravel usa o mesmo; se não, ele cria um. Esse id vai junto nas quatro chamadas e aparece em todas as linhas de log da compra, então dá para seguir uma compra assim:

```bash
docker compose logs --no-log-prefix imdtravel | grep <cid>
```

Para parar, `docker compose down` remove os containers e mantém as vendas no volume `sales-data`. Com `docker compose down -v`, o volume também é apagado.

Os endereços das dependências e a pasta do banco já estão definidos no `docker-compose.yml`. Os parâmetros das estratégias de tolerância a falhas estão em [Parâmetros das estratégias](#parâmetros-das-estratégias).

| Variável | Valor |
|---|---|
| `AIRLINESHUB_URL` | `http://airlineshub:8080` |
| `EXCHANGE_URL` | `http://exchange:8080` |
| `FIDELITY_URL` | `http://fidelity:8080` |
| `SALES_DIR` | `/data` |

Se a rede tiver inspeção TLS e o `pip` não conseguir baixar os pacotes durante o build, dá para passar o certificado raiz da rede como segredo de build `pip_ca` num `docker-compose.override.yml` local.

### Ligando as falhas

O `docker-compose.yml` usa as imagens `:parte2` do AirlinesHub, do Exchange e do Fidelity, que são as que têm injeção de falhas, e compila o nosso IMDTravel. Cada operação tem um tipo de falha fixo, controlado por duas variáveis: a probabilidade e a duração da falha em segundos. Todas começam em `0`, ou seja, sem falha.

| Cenário | Operação | Probabilidade | Duração (s) |
|---|---|---|---|
| `tempo` | `GET /flight` | `FAULT_FLIGHT_P` | `FAULT_FLIGHT_TTL_SEC` |
| `resposta` | `GET /convert` | `FAULT_CONVERT_P` | `FAULT_CONVERT_TTL_SEC` |
| `omissao` | `POST /sell` | `FAULT_SELL_P` | `FAULT_SELL_TTL_SEC` |
| `crash` | `POST /bonus` | `FAULT_BONUS_P` | `FAULT_BONUS_TTL_SEC` |

Para ver uma falha acontecendo, usamos o [`cenario.sh`](cenario.sh), que precisa de `bash`, `curl` e `jq` (no Windows, pelo Git Bash). Com o sistema no ar:

```bash
bash ./cenario.sh normal 0 0 1
```

Os argumentos são o cenário, a probabilidade, a duração da falha e quantas compras fazer. O exemplo acima faz uma compra sem falha e mostra o status HTTP, a duração, os assentos consumidos, as vendas registradas e os bônus creditados. Cada execução recria as dependências e volta o estoque ao início, mas as vendas do IMDTravel continuam no volume `sales-data`.

Rodamos os cinco cenários duas vezes: [com a versão da Parte 1](tests/parte2/antes/README.md) e [com a versão final](tests/parte2/depois/README.md). A comparação entre as duas está no segundo link.

## Resposta da compra

| Status | Quando acontece | Corpo |
|---|---|---|
| `201` | O AirlinesHub confirmou a venda (`POST /sell` respondeu 201). | `transactionId`, `flight`, `day`, `user`, `valueUSD`, `valueBRL`, `rate`, `rateAsOf`, `bonus`, `degraded` e `degradations` |
| `200` | O `POST /sell` foi enviado, mas a confirmação não voltou (omissão). O IMDTravel não sabe se o assento foi vendido e não repete o pedido. | `status: "unknown"`, `flight`, `day`, `user`, os valores calculados, `message`, `degraded: true` e `degradations` |
| `400` | Pedido inválido. | `error` |
| `404` | Voo ou dia fora do catálogo. | `error: "not-found"`, `degraded`, `degradations` |
| `409` | Voo esgotado. | `error: "sold-out"`, `degraded`, `degradations` |
| `500` | Uma dependência falhou e não havia alternativa: `flight-unavailable`, `exchange-rate-unavailable` ou `sell-unavailable`. Nesses casos o `/sell` não chegou a ser enviado, então nenhum assento foi consumido. | `error`, `degraded`, `degradations` |
| `504` | O `/flight` não respondeu a tempo e não havia preço em cache (`flight-timeout`), ou o prazo total acabou (`purchase-timeout`). | `error`, `degraded`, `degradations` |

Quando a compra só dá certo usando alguma alternativa, a resposta vem com `degraded: true`, e `degradations` diz qual foi:

| Valor | Significado |
|---|---|
| `flight-price-cached` | O `GET /flight` falhou ou demorou, e o preço veio do cache do mesmo (voo, dia), com no máximo `FLIGHT_CACHE_MAX_AGE_SEC` de idade. |
| `exchange-rate-cached` | O `GET /convert` falhou ou veio inválido, e usamos a última taxa válida, com no máximo `EXCHANGE_CACHE_MAX_AGE_SEC` de idade. |
| `sell-confirmation-unknown` | Omissão no `POST /sell`: resposta `200` com `status: "unknown"`. |
| `bonus-pending` | A venda foi confirmada e gravada, mas o bônus ainda não foi creditado. Ele fica guardado no SQLite e é entregue uma única vez quando o Fidelity voltar. |

## Parâmetros das estratégias

Todos os parâmetros são variáveis de ambiente com valor padrão no [`docker-compose.yml`](docker-compose.yml). O [`config.py`](imdtravel/config.py) confere os valores quando o IMDTravel sobe, e se algum for inválido o serviço não inicia.

| Variável | Valor | Por que esse valor |
|---|---|---|
| `PURCHASE_TIMEOUT_MS` | `5000` | É o limite de 5 s da P1, contado a partir da chegada do pedido. |
| `PURCHASE_RESPONSE_MARGIN_MS` | `250` | Parte do prazo que guardamos para montar e enviar a resposta depois de interromper a compra. Com ela, o `504` sai por volta de 4,75 s ([prazo.txt](tests/parte2/prazo.txt)). |
| `EXCHANGE_RATE_MIN` / `EXCHANGE_RATE_MAX` | `5.0` / `6.0` | É a faixa da P2, a mesma que o Exchange usa (`EXCHANGE_MIN`/`EXCHANGE_MAX`). |
| `EXCHANGE_CACHE_MAX_AGE_SEC` | `60` | Contamos a idade pelo `asOf` que o Exchange manda. Como a taxa varia no máximo 0,3% a cada 10 s, em 60 s ela fica a menos de 2% da taxa atual, e a taxa guardada já passou pela validação da faixa. |
| `FLIGHT_TIMEOUT_MS` | `1500` | Quanto esperamos o `/flight` quando já temos o preço em cache. Normalmente ele responde em dezenas de milissegundos (73 ms na BASELINE). Desistindo em 1,5 s e usando o cache, ainda sobram mais de 3 s para o resto da compra. |
| `FLIGHT_RESERVE_MS` | `1500` | Sem preço em cache, deixamos o `/flight` esperar até sobrar esse tempo no prazo, o que dá uns 3,25 s de espera. A reserva cobre `/convert`, `/sell`, a gravação e o bônus, que no cenário normal somam até cerca de 1,1 s (só o `/sell` leva de 300 a 900 ms). É por causa dela que a falha de 3 s do cenário `tempo` não derruba as primeiras compras. |
| `FLIGHT_CACHE_MAX_AGE_SEC` | `300` | O AirlinesHub sempre devolve o mesmo preço para o mesmo (voo, dia). Mesmo assim, a P6 pede uma idade máxima, e ela limita por quanto tempo reaproveitamos um preço. |
| `SELL_TIMEOUT_MS` | `2500` | O `/sell` leva de 300 a 900 ms, e 2,5 s é quase o triplo do pior caso normal. Passou disso, tratamos como omissão e respondemos `200` bem antes do prazo. |
| `BONUS_TIMEOUT_MS` | `1000` | Nas medições, o Fidelity respondeu entre 2 e 50 ms. Um segundo dá bastante folga e ainda cabe no prazo mesmo depois de um `/flight` lento. Na prática, o limite é o menor valor entre esse e o que sobra do prazo. |
| `BONUS_RETRY_INTERVAL_SEC` | `2` | De quanto em quanto tempo o worker tenta reenviar os bônus pendentes. Nos testes, depois que o Fidelity voltou, o bônus foi entregue em 2 a 4 s. |
| `CIRCUIT_FAILURE_THRESHOLD` | `3` | Quantas falhas seguidas abrem o disjuntor de uma operação. Uma falha isolada não bloqueia as compras, e numa falha persistente só gastamos 3 chamadas antes de abrir. Com 5, nenhuma das 5 compras dos cenários se beneficiaria. |
| `CIRCUIT_OPEN_SEC` | `5` | Tempo que o disjuntor fica aberto antes de deixar passar uma chamada de teste. Escolhemos pela duração das falhas nos cenários (3 a 10 s): a dependência com problema recebe no máximo uma chamada a cada 5 s, e quando ela se recupera o IMDTravel volta a usá-la em até 5 s. |

## Rastreabilidade

Usamos os padrões do livro *Patterns for Fault Tolerant Software* (Hanmer, 2007). O número entre parênteses é o número do padrão no livro.

| Falha tolerada | Estratégia adotada (padrão do catálogo) | Onde está no código | Teste que demonstra |
|---|---|---|---|
| **P1** Prazo total de 5 s | Um prazo único por compra, repartido entre as chamadas: [Watchdog (18)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch05.html) | `RequestMiddleware`, `call_dependency` e `resolve_flight_price` em [`main.py`](imdtravel/main.py); `SalesStore.record` em [`sales.py`](imdtravel/sales.py) | [`prazo.py`](tests/parte2/prazo.py) ([saída](tests/parte2/prazo.txt)) |
| **P2** Nenhum valor inválido | A taxa é conferida antes do uso: [Complete Parameter Checking (14)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch05.html). A taxa inválida não passa do cálculo: [Error Containment Barrier (13)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch05.html) | `validate_exchange_payload` em [`exchange.py`](imdtravel/exchange.py); `resolve_exchange_quote` em [`main.py`](imdtravel/main.py) | [`test_exchange_unit.py`](tests/parte2/test_exchange_unit.py), [`cambio.py`](tests/parte2/cambio.py) ([saída](tests/parte2/cambio.txt)), cenário [`resposta`](tests/parte2/depois/resposta.txt) |
| **P3** No máximo um assento por compra | O `/sell` é enviado no máximo uma vez: [Limit Retries (35)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch06.html), com limite zero | `execute_sell` em [`main.py`](imdtravel/main.py) | [`test_sell_omission_unit.py`](tests/parte2/test_sell_omission_unit.py), [`omissao.py`](tests/parte2/omissao.py) ([saída](tests/parte2/omissao.txt)), [`circuito.py`](tests/parte2/circuito.py), cenário [`omissao`](tests/parte2/depois/omissao.txt) |
| **P4** Resposta honesta | `201` só com a confirmação da venda: [Acknowledgement (17)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch05.html). Compras que usaram alternativa vêm marcadas: [Marked Data (56)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch07.html) | `execute_sell`, `BuyTicketUncertainResponse` e `_purchase_error_response` em [`main.py`](imdtravel/main.py) | [`test_sell_omission_unit.py`](tests/parte2/test_sell_omission_unit.py), [`omissao.py`](tests/parte2/omissao.py) |
| **P5** O Fidelity não é essencial | Venda e bônus pendente na mesma transação: [Checkpoint (37)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch06.html). O worker entrega o bônus quando o Fidelity volta: [Deferrable Work (43)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch07.html) e [Roll-Forward (33)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch06.html). Antes de reenviar, ele confere o `/points`: [Correcting Audits (2)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch04.html) | `SalesStore.record` e tabela `bonuses` em [`sales.py`](imdtravel/sales.py); `BonusDispatcher` em [`bonus.py`](imdtravel/bonus.py); `finalize_confirmed_sale` e `deliver_bonus_inline` em [`main.py`](imdtravel/main.py) | [`test_bonus_unit.py`](tests/parte2/test_bonus_unit.py), [`bonus.py`](tests/parte2/bonus.py) ([saída](tests/parte2/bonus.txt)), cenário [`crash`](tests/parte2/depois/crash.txt) |
| **P6** Compra possível sob Tempo e Resposta | Último preço e última taxa válidos guardados em cache: [Checkpoint (37)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch06.html). Espera do `/flight` definida pelo tempo medido: [Realistic Threshold (19)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch05.html) | `FlightPriceCache` em [`flight.py`](imdtravel/flight.py); `ExchangeRateCache` em [`exchange.py`](imdtravel/exchange.py); `resolve_flight_price` e `resolve_exchange_quote` em [`main.py`](imdtravel/main.py) | [`test_flight_unit.py`](tests/parte2/test_flight_unit.py), [`test_exchange_unit.py`](tests/parte2/test_exchange_unit.py), [`voo.py`](tests/parte2/voo.py) ([saída](tests/parte2/voo.txt)), [`cambio.py`](tests/parte2/cambio.py), cenário [`tempo`](tests/parte2/depois/tempo.txt) |
| **P7** Falha rápida e volta sozinha | Um disjuntor por operação: [Error Containment Barrier (13)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch05.html), [Limit Retries (35)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch06.html) e [Realistic Threshold (19)](https://www.oreilly.com/library/view/patterns-for-fault/9780470319796/ch05.html) | [`circuit.py`](imdtravel/circuit.py); `resolve_flight_price`, `resolve_exchange_quote` e `execute_sell` em [`main.py`](imdtravel/main.py); `BonusDispatcher.deliver` em [`bonus.py`](imdtravel/bonus.py) | [`test_circuit_unit.py`](tests/parte2/test_circuit_unit.py), [`circuito.py`](tests/parte2/circuito.py) ([saída](tests/parte2/circuito.txt)) |

### Como cada estratégia funciona

**P1.** Marcamos o início da compra num relógio monotônico, assim que o pedido chega. Cada chamada às dependências recebe só o que sobra desse prazo, e os limites de cada chamada (`FLIGHT_TIMEOUT_MS`, `SELL_TIMEOUT_MS`, `BONUS_TIMEOUT_MS` e a reserva do `/flight` sem cache) nunca passam desse saldo. O `prazo.py` testa 9 casos, inclusive com as quatro falhas ligadas ao mesmo tempo e com o Exchange pausado.

**P2.** A taxa do Exchange só é usada depois de conferida: ela tem que ser numérica, finita, estar entre 5,0 e 6,0 e vir com `asOf` em ISO-8601 com fuso. Se for inválida, é descartada antes do cálculo, então nunca chega ao `/sell`, à resposta nem ao `/sales`.

**P3.** O `POST /sell` é enviado uma vez só e nunca é repetido, nem depois de uma omissão, porque nesse caso não dá para saber se o assento foi vendido. Com o disjuntor do `/sell` aberto, nem essa primeira tentativa é enviada.

**P4.** Só respondemos `201` depois que o AirlinesHub confirma a venda. Se a confirmação não chega, a resposta é `200` com `status: "unknown"`. Toda compra que precisou de alguma alternativa vem marcada em `degraded` e `degradations`.

**P5.** A venda e o bônus pendente são gravados juntos, na mesma transação do SQLite. A compra tenta creditar o bônus uma vez. Se não conseguir, responde `201` com `bonus-pending`, e um worker termina a entrega quando o Fidelity volta, mesmo que o IMDTravel tenha reiniciado nesse meio-tempo. Quando uma tentativa fica sem resposta, não dá para saber se o crédito entrou. Por isso, antes de reenviar, o worker consulta o `GET /points` duas vezes, em ciclos diferentes, e cada bônus é creditado exatamente uma vez.

**P6.** Guardamos o último preço válido de cada (voo, dia) e a última taxa válida, e usamos esses valores quando a dependência falha, desde que estejam dentro da idade máxima. O tempo de espera pelo `/flight` saiu do tempo que medimos para ele e muda conforme já exista ou não preço em cache.

**P7.** Cada operação (`/flight`, `/convert`, `/sell` e `/bonus`) tem o seu disjuntor. Depois de 3 falhas seguidas ele abre, e a compra responde na hora, sem chamar a dependência. Passados 5 s, ele deixa passar uma única chamada de teste e fecha de novo se ela der certo. Assim a falha de uma operação não atrapalha as outras, e a dependência com problema para de receber chamadas.

## Como rodar os testes da Parte 2

Precisa do Docker Desktop aberto e de Python 3 na máquina. Os scripts só usam a biblioteca padrão. Cada teste de integração sobe o seu próprio projeto Compose, com volume próprio, e apaga tudo no final, então não atrapalha o sistema que estiver rodando.

Os testes unitários rodam dentro da imagem do IMDTravel ([saída](tests/parte2/unitarios.txt)):

```bash
docker compose build imdtravel
docker compose run --rm --no-deps -v "$(pwd)/tests:/app/tests:ro" imdtravel \
    python -m unittest discover -v -s tests/parte2 -p "test_*.py"
```

No Git Bash do Windows, coloque `MSYS_NO_PATHCONV=1` antes do `docker compose run` e troque `$(pwd)` por `$(pwd -W)`.

Os testes de integração usam as imagens `:parte2` e ligam as falhas pelas variáveis `FAULT_*`. No Git Bash, rodamos com `PYTHONIOENCODING=utf-8` na frente do comando para a saída com acentos funcionar no terminal.

| Comando | Propriedades | O que verifica | Saída |
|---|---|---|---|
| `python tests/parte2/prazo.py` | P1 | Uma compra para cada tipo de falha, duas combinações, o Exchange pausado e as quatro falhas juntas. Todas respondem em até 5 s. | [prazo.txt](tests/parte2/prazo.txt) |
| `python tests/parte2/cambio.py` | P2, P6 | A taxa inválida nunca é usada. Com cache dentro da idade máxima, a compra usa a taxa guardada; sem cache ou com cache vencido, é recusada. | [cambio.txt](tests/parte2/cambio.txt) |
| `python tests/parte2/voo.py` | P1, P6 | Com `/flight` lento e preço em cache, a compra usa o cache. O cache só vale para o mesmo (voo, dia), e cache vencido é recusado. Sem cache, a compra espera o `/flight` dentro do prazo. | [voo.txt](tests/parte2/voo.txt) |
| `python tests/parte2/omissao.py` | P3, P4 | Compra normal com `degraded: false`, compras com câmbio ou voo do cache marcadas em `degradations` e `409` para voo esgotado. Na omissão do `/sell`, a resposta é `200` com `status: "unknown"`, no máximo um assento por compra e nenhuma venda ou bônus gravado. | [omissao.txt](tests/parte2/omissao.txt) |
| `python tests/parte2/bonus.py` | P5 | Com o Fidelity fora, a compra dá `201` com `bonus-pending`, o bônus continua pendente depois de reiniciar o IMDTravel e é creditado uma vez quando o Fidelity volta. Com o Fidelity pausado, a tentativa sem resposta é conferida e creditada uma vez. | [bonus.txt](tests/parte2/bonus.txt) |
| `python tests/parte2/circuito.py` | P7 | Omissão, taxa inválida e Fidelity fora por bastante tempo. Depois de 3 falhas as respostas ficam rápidas, a dependência recebe menos chamadas e tudo volta ao normal sem reiniciar. | [circuito.txt](tests/parte2/circuito.txt) |

O teste do P7 usa uma janela de abertura de 15 s nos cenários de venda e câmbio para medir as recusas rápidas antes da próxima sondagem. No cenário do Fidelity, a janela é de 5 s para observar as tentativas do worker durante a falha. Essas configurações valem para o projeto Docker Compose criado pelo teste.

Também rodamos de novo o teste da Parte 1, com o sistema no ar: `bash ./testes.sh --com-falhas` ([saída](tests/parte2/regressao-parte1.txt)). As duas verificações da seção 7 falham, e isso já era esperado. Elas conferem o comportamento da BASELINE quando o Fidelity está fora (`500` sem venda gravada), e agora a compra responde `201` e grava a venda, por causa da P5.

Os cinco cenários do `cenario.sh`, com os mesmos parâmetros usados na BASELINE, estão em [tests/parte2/depois/README.md](tests/parte2/depois/README.md), junto com os comandos para repetir.

## Parte 3

O [guia de execução](evidencias/README.md) descreve como testar a [BASELINE](evidencias/baseline/README.md#reprodução) e a [FAULT-TOLERANT](evidencias/fault-tolerant/README.md#reprodução). Cada versão recebeu os mesmos 120 pedidos, com até quatro compras simultâneas e as [quatro falhas ativas](evidencias/falhas-juntas.json).

O [relatório técnico em PDF](Relat%C3%B3rio%20Final.pdf) apresenta a [comparação das execuções de 7 de dezembro](evidencias/comparacao.md). A [demonstração de 13 de dezembro](evidencias/README.md#demonstração-gravada) repetiu o experimento com os mesmos parâmetros. As contagens variam porque os serviços sorteiam as falhas a cada execução.

## Catálogo

Usamos o catálogo padrão: 3 voos e 7 dias, de `2026-12-01` a `2026-12-07`, com 20 assentos em cada par (voo, dia).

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

## Testes da Parte 1

Na Parte 1 usamos o `testes.sh`, que precisa de `bash`, `curl` e `jq`. No Windows rodamos pelo Git Bash e instalamos o `jq` com `winget install --id jqlang.jq --exact`.

| Comando | O que faz |
|---|---|
| `bash ./testes.sh` | Testa o sistema que está no ar: health, compra, cálculo, pontos, correlação, erros e 25 compras ao mesmo tempo para 20 assentos. |
| `bash ./testes.sh --com-falhas` | Faz tudo isso e mais uma compra com o Fidelity parado. |
| `bash ./testes.sh --reiniciar --com-falhas` | Apaga as vendas e sobe tudo do zero antes de testar. |

| Teste | Resultado | Evidência |
|---|---|---|
| `testes.sh` na nossa versão | 40 verificações aprovadas. As 25 compras simultâneas deram 20 × `201` e 5 × `409`. | [imdtravel-python-funcional.txt](tests/imdtravel-python-funcional.txt) |
| Persistência e rastreabilidade | O `/sales` continuou igual depois de reiniciar, recriar e derrubar os containers. Conseguimos seguir a compra nos logs pelo `X-Correlation-Id`. | [persistencia.txt](tests/persistencia.txt), [rastreabilidade.txt](tests/rastreabilidade.txt) |
| Fidelity fora do ar | 43 verificações aprovadas. A compra deu `500` em cerca de 5 s, o assento foi vendido e a venda não foi gravada. No fim, o AirlinesHub tinha 24 assentos vendidos e o `/sales`, 22 vendas. | [imdtravel-python-com-falhas.txt](tests/imdtravel-python-com-falhas.txt), [fidelity-indisponivel.txt](tests/fidelity-indisponivel.txt) |
| IMDTravel morre depois do `/sell` | O cliente ficou sem resposta, o assento foi vendido e a venda não foi gravada. | [falha-imdtravel-apos-sell.txt](tests/falha-imdtravel-apos-sell.txt) |
| `/sell` responde `500` depois de vender | Na Parte 1 só deu para analisar pelo código. Medimos esse caso na Parte 2, no cenário `omissao`. | [tests/README.md](tests/README.md#o-sell-responde-500-depois-de-vender) |

O passo a passo e os números de cada teste da Parte 1 estão no [relatório de testes](tests/README.md).
