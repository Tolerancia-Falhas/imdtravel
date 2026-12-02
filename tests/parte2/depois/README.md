# Parte 2 · Cenários na versão final

Executamos os cenários em 02/12/2026, no Windows com Docker Desktop e Git Bash, com o código da tag `FAULT-TOLERANT`. Os parâmetros e o procedimento são os mesmos da [BASELINE](../antes/README.md):

- cinco compras para o mesmo voo (`IMD200`, dia `2026-12-05`), com um usuário próprio por cenário;
- intervalo de um segundo entre os disparos;
- estoque de 20 assentos no início de cada cenário;
- projeto Compose separado, na porta `8082`.

O `cenario.sh` reinicia o IMDTravel no começo de cada cenário. Por isso, todos começam com os caches vazios e os disjuntores fechados.

## Antes × depois

Os tempos são as durações medidas pelo `curl` no cliente, arredondadas para duas casas decimais.

| Cenário | Respostas antes | Respostas depois | Duração antes | Duração depois | Assentos consumidos | Vendas em `/sales` | Bônus em `/points` |
|---|---|---|---:|---:|---|---|---|
| [Normal](normal.txt) | 5 × `201` | 5 × `201` | 0,85–1,08 s | 0,65–1,57 s | 5 → 5 | 5 → 5 | 5 → 5 |
| [Tempo](tempo.txt) | 5 × `201` | 5 × `201` | 1,52–4,19 s | 1,79–4,26 s | 5 → 5 | 5 → 5 | 5 → 5 |
| [Resposta](resposta.txt) | 3 × `201`, 2 × `500` | 5 × `500` | 0,23–1,11 s | 0,23–0,35 s | 4 → 0 | 3 → 0 | 4 → 0 |
| [Omissão](omissao.txt) | 5 × `500` | 5 × `200` | 1,94–54,82 s | 1,12–2,80 s | 5 → 5 | 0 → 0 | 0 → 0 |
| [Crash](crash.txt) | 5 × `500` | 5 × `201` | 0,66–1,12 s | 0,60–1,22 s | 5 → 5 | 0 → 5 | 0 → 5, depois da falha |

Em todos os cenários, todas as compras responderam em menos de 5 s. Nenhuma venda foi gravada com taxa fora da faixa, nenhuma compra consumiu mais de um assento e nenhum bônus foi creditado duas vezes.

### Normal

O comportamento é o mesmo da BASELINE. A primeira compra (1,57 s) é a primeira depois do reinício do IMDTravel, quando as conexões com as dependências ainda estão sendo abertas.

### Tempo

As cinco compras foram concluídas.

- **Compras 1 a 3.** Não havia preço em cache, porque o IMDTravel acabara de reiniciar. Sem cache, o IMDTravel espera o `/flight` até restar `FLIGHT_RESERVE_MS` no prazo, cerca de 3,25 s. As três receberam o preço no fim da janela de 3 s: o AirlinesHub registrou atrasos de 3,0 s, 2,0 s e 1,0 s.
- **Compras 4 e 5.** A compra 4 abriu uma nova janela de 3 s quando o preço trazido pela compra 1 já estava no cache. A compra 5 caiu nessa janela, com 1,96 s de atraso. Com preço em cache, o limite é `FLIGHT_TIMEOUT_MS` (1,5 s), menor que os dois atrasos. Por isso, as duas compras usaram o preço em cache (`flight-price-cached`) e terminaram em 2,64 s e 2,18 s, sem esperar o fim da janela.
- **Duração máxima.** Os 4,26 s são da compra 1: 3,05 s de `/flight` e 0,87 s de `/sell`, o mesmo caminho da BASELINE.

Com a janela de 3 s deste cenário, a BASELINE também concluía as compras. A diferença aparece com janelas maiores. No [`prazo.py`](../prazo.txt), uma janela de 10 s sem cache resulta em `504` em 3,26 s. No [`voo.py`](../voo.txt), compras com preço em cache terminam em cerca de 2,3 s.

### Resposta

- **Resultado.** As cinco compras foram recusadas com `500 exchange-rate-unavailable`, sem consumir assento.
- **Antes.** Três vendas foram gravadas com taxa fora da faixa (zero e `54838000`), e quatro assentos foram consumidos.
- **Por que recusou.** O IMDTravel acabara de reiniciar, então não havia taxa válida em cache para usar. A compra é recusada antes do `/sell`.
- **Disjuntor.** O Exchange recebeu só três chamadas, com as variantes `zero`, `nao_numerico` e `absurdo`. Depois da terceira taxa inválida, o disjuntor de `/convert` abriu, e as compras 4 e 5 foram recusadas sem chamar o Exchange.

### Omissão

- **Resultado.** As cinco compras responderam `200` com `status: "unknown"` e `degradations: ["sell-confirmation-unknown"]`, em no máximo 2,8 s. Na BASELINE, todas responderam `500`, e uma delas levou 54,8 s.
- **Assentos, vendas e bônus.** O AirlinesHub vendeu cinco assentos, um por compra, sem nova tentativa. Como o IMDTravel não sabe se a venda aconteceu, não grava a venda nem credita o bônus, e diz isso na resposta.
- **O aviso de divergência do `cenario.sh`.** Ele é inerente à falha de Omissão: o modelo do professor vende o assento e não devolve a confirmação.
- **Disjuntor.** Não chegou a agir neste cenário. As cinco compras foram enviadas em 4 s, antes de a primeira omissão ser detectada pelo timeout de 2,5 s do `/sell`.
- **Compras 4 e 5.** Terminaram antes (2,18 s e 1,12 s) porque o AirlinesHub fecha a conexão no fim da janela de 5 s.

### Crash

- **Resultado.** As cinco compras responderam `201` com `degradations: ["bonus-pending"]`, e as cinco vendas estão em `/sales`. Na BASELINE, todas responderam `500` depois de consumir o assento, sem venda gravada.
- **Por que o balanço mostra 0 bônus.** Com `p=1`, cada `POST /bonus` derruba o Fidelity de novo por 10 s, então nenhum bônus pode entrar enquanto a falha está ligada. O balanço do script, feito com a falha ligada, mostra 0 bônus.
- **Disjuntor.** O log da compra 1 mostra o worker respeitando o disjuntor. As chamadas são recusadas a cada ciclo de 2 s, e a única sonda, às 21:09:16, falha e reabre o disjuntor.
- **Depois que a falha foi desligada.** O `cenario.sh` recriou o Fidelity com `p=0` e reiniciou o IMDTravel. As pendências gravadas no SQLite foram entregues, e a consulta ao `/points`, no fim de [crash.txt](crash.txt), mostra cinco créditos, um por `cid`.

## Reprodução

No Git Bash, a partir da tag `FAULT-TOLERANT`, com Docker, `curl` e `jq` disponíveis:

```bash
export COMPOSE_PROJECT_NAME=imdtravel-ft-cenarios
export IMDTRAVEL_HOST_PORT=8082
export IMAGE_TAG=parte2
export INTERVALO=1
export MANTER=0
docker compose up -d --build --wait
bash ./cenario.sh normal 0 0 5
bash ./cenario.sh tempo 1 3 5
bash ./cenario.sh resposta 1 0 5
bash ./cenario.sh omissao 1 5 5
bash ./cenario.sh crash 1 10 5
docker compose exec -T imdtravel curl -s "http://fidelity:8080/points?user=<usuário do cenário crash>" | jq -c '.entries[] | {cid, bonus}'
docker compose down
```

O usuário do cenário `crash` aparece na terceira linha da saída do script. Antes da consulta ao `/points`, espere alguns segundos depois que o script terminar, para o worker entregar as pendências.
