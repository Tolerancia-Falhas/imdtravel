# Cenários na versão final

Repetimos os cenários da [BASELINE](../antes/README.md) com a versão final, a da tag `FAULT-TOLERANT`, em 02/12/2026, também no Windows com Docker Desktop e Git Bash. Os parâmetros são os mesmos:

- cinco compras do mesmo voo (`IMD200`, dia `2026-12-05`), com um usuário diferente por cenário;
- um segundo entre os disparos;
- 20 assentos no começo de cada cenário;
- projeto Compose separado, na porta `8082`.

O `cenario.sh` reinicia o IMDTravel no começo de cada cenário, então todos começam com o cache vazio e os disjuntores fechados.

## Antes e depois

Os tempos são os medidos pelo `curl` no cliente, arredondados para duas casas decimais.

| Cenário | Respostas antes | Respostas depois | Duração antes | Duração depois | Assentos consumidos | Vendas no `/sales` | Bônus no `/points` |
|---|---|---|---:|---:|---|---|---|
| [Normal](normal.txt) | 5 × `201` | 5 × `201` | 0,85–1,08 s | 0,65–1,57 s | 5 → 5 | 5 → 5 | 5 → 5 |
| [Tempo](tempo.txt) | 5 × `201` | 5 × `201` | 1,52–4,19 s | 1,79–4,26 s | 5 → 5 | 5 → 5 | 5 → 5 |
| [Resposta](resposta.txt) | 3 × `201`, 2 × `500` | 5 × `500` | 0,23–1,11 s | 0,23–0,35 s | 4 → 0 | 3 → 0 | 4 → 0 |
| [Omissão](omissao.txt) | 5 × `500` | 5 × `200` | 1,94–54,82 s | 1,12–2,80 s | 5 → 5 | 0 → 0 | 0 → 0 |
| [Crash](crash.txt) | 5 × `500` | 5 × `201` | 0,66–1,12 s | 0,60–1,22 s | 5 → 5 | 0 → 5 | 0 → 5, depois da falha |

Em todos os cenários as compras responderam em menos de 5 s. Nenhuma venda foi gravada com taxa fora da faixa, nenhuma compra consumiu mais de um assento e nenhum bônus foi creditado duas vezes.

### Normal

Ficou igual à BASELINE. A primeira compra (1,57 s) demorou um pouco mais porque é a primeira depois do reinício do IMDTravel, quando as conexões com as dependências ainda estão sendo abertas.

### Tempo

As cinco compras foram concluídas.

As compras 1 a 3 não tinham preço em cache, porque o IMDTravel tinha acabado de reiniciar. Nesse caso, ele espera o `/flight` até sobrar `FLIGHT_RESERVE_MS` no prazo, o que dá uns 3,25 s. As três receberam o preço no fim da janela de 3 s, e o AirlinesHub registrou atrasos de 3,0 s, 2,0 s e 1,0 s.

A compra 4 abriu uma nova janela de 3 s quando o preço trazido pela compra 1 já estava no cache, e a compra 5 caiu nessa mesma janela, com 1,96 s de atraso. Com preço em cache, o IMDTravel espera só `FLIGHT_TIMEOUT_MS` (1,5 s), que é menos que os dois atrasos. Por isso as duas usaram o preço do cache (`flight-price-cached`) e terminaram em 2,64 s e 2,18 s, sem esperar a janela acabar.

A maior duração, 4,26 s, foi da compra 1: 3,05 s no `/flight` e 0,87 s no `/sell`, o mesmo caminho da BASELINE.

Com uma janela de só 3 s, a BASELINE também conseguia concluir as compras. A diferença aparece com janelas maiores. No [`prazo.py`](../prazo.txt), uma janela de 10 s sem cache dá `504` em 3,26 s, e no [`voo.py`](../voo.txt) as compras com preço em cache terminam em cerca de 2,3 s.

### Resposta

As cinco compras foram recusadas com `500 exchange-rate-unavailable`, e nenhum assento foi consumido. Na BASELINE, três vendas tinham sido gravadas com taxa fora da faixa (zero e `54838000`) e quatro assentos foram consumidos. Como o IMDTravel tinha acabado de reiniciar, não havia taxa válida em cache para usar no lugar, então a compra é recusada antes do `/sell`.

O Exchange recebeu só três chamadas, com as variantes `zero`, `nao_numerico` e `absurdo`. Na terceira taxa inválida, o disjuntor do `/convert` abriu, e as compras 4 e 5 foram recusadas sem chamar o Exchange.

### Omissão

As cinco compras responderam `200` com `status: "unknown"` e `degradations: ["sell-confirmation-unknown"]`, em no máximo 2,8 s. Na BASELINE, todas deram `500`, e uma delas demorou 54,8 s.

O AirlinesHub vendeu cinco assentos, um por compra, porque o IMDTravel não repete o `/sell`. Como o IMDTravel não sabe se a venda aconteceu, ele não grava a venda nem credita o bônus, e avisa isso na resposta. Por isso o `cenario.sh` mostra um aviso de divergência entre assentos e vendas. Isso é esperado nessa falha, em que o AirlinesHub vende o assento e não devolve a confirmação.

O disjuntor não chegou a agir aqui. As cinco compras foram disparadas em 4 s, antes de a primeira omissão ser detectada pelo timeout de 2,5 s do `/sell`. As compras 4 e 5 terminaram antes (2,18 s e 1,12 s) porque o AirlinesHub fecha a conexão no fim da janela de 5 s.

### Crash

As cinco compras responderam `201` com `degradations: ["bonus-pending"]`, e as cinco vendas estão no `/sales`. Na BASELINE, todas deram `500` depois de consumir o assento, e nenhuma venda foi gravada.

O balanço do script mostra 0 bônus porque foi feito com a falha ainda ligada. Com `p=1`, cada `POST /bonus` derruba o Fidelity de novo por 10 s, então nenhum bônus consegue entrar enquanto a falha está ativa. No log da compra 1 dá para ver o worker respeitando o disjuntor: as chamadas são recusadas a cada ciclo de 2 s, e a única chamada de teste, às 21:09:16, falha e o disjuntor abre de novo.

Depois disso, o `cenario.sh` recriou o Fidelity com `p=0` e reiniciou o IMDTravel. Os bônus pendentes que estavam no SQLite foram entregues, e a consulta ao `/points` no fim do [crash.txt](crash.txt) mostra cinco créditos, um por `cid`.

## Como repetir

No Git Bash, a partir da tag `FAULT-TOLERANT`, com Docker, `curl` e `jq` instalados:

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

O usuário do cenário `crash` aparece na terceira linha da saída do script. Antes de consultar o `/points`, espere alguns segundos depois que o script terminar, para o worker entregar os bônus pendentes.
