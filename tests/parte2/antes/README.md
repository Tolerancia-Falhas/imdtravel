# Medições da BASELINE com falhas

Antes de mexer no código, rodamos os cinco cenários com a versão da Parte 1 para ter com o que comparar depois. Fizemos isso em 29/11/2026, no Windows com Docker Desktop e Git Bash. O código do IMDTravel é o da tag `BASELINE` (`7e5089e`), e o ambiente é o do commit `7c41a6c`, que já usa as imagens `:parte2` das dependências, com a injeção de falhas.

Em cada cenário disparamos cinco compras do mesmo voo (`IMD200`, dia `2026-12-05`), com um usuário diferente por cenário e um segundo entre um disparo e outro. O script recria as dependências, então todo cenário começa com 20 assentos. Rodamos tudo num projeto Compose separado, com volume SQLite próprio, na porta `8082`.

## Resultados

Os tempos são os medidos pelo `curl` no cliente, arredondados para duas casas decimais. Os arquivos de cada cenário têm os valores de cada compra e os eventos dos logs.

| Cenário | Probabilidade | Duração da falha | Respostas HTTP | Menor e maior duração | Assentos consumidos | Vendas no `/sales` | Bônus no `/points` |
|---|---:|---:|---|---:|---:|---:|---:|
| [Normal](normal.txt) | 0 | 0 s | 5 × `201` | 0,85–1,08 s | 5 | 5 | 5 |
| [Tempo](tempo.txt) | 1 | 3 s | 5 × `201` | 1,52–4,19 s | 5 | 5 | 5 |
| [Resposta](resposta.txt) | 1 | 0 s | 3 × `201`, 2 × `500` | 0,23–1,11 s | 4 | 3 | 4 |
| [Omissão](omissao.txt) | 1 | 5 s | 5 × `500` | 1,94–54,82 s | 5 | 0 | 0 |
| [Crash](crash.txt) | 1 | 10 s | 5 × `500` | 0,66–1,12 s | 5 | 0 | 0 |

No cenário **Tempo**, a consulta lenta fez a maior duração subir de 1,08 s para 4,19 s, mas as cinco vendas e os cinco bônus chegaram.

O **Resposta** foi o mais grave. Três vendas foram confirmadas e gravadas com taxa fora da faixa: duas com taxa zero e uma com taxa `54838000`. A taxa negativa deu `500` na validação do registro da venda, mas só depois de consumir um assento e creditar o bônus. A taxa não numérica deu `500` na conversão, antes do `/sell`.

Na **Omissão**, o AirlinesHub consumiu os cinco assentos e não devolveu nenhuma confirmação. A primeira compra levou 54,82 s no `curl`. No log do IMDTravel, a mesma compra levou 5.066 ms, sendo 5.004 ms na chamada ao `/sell`. Não descobrimos de onde vem essa diferença entre as duas medições.

No **Crash**, a queda do Fidelity fez as cinco compras responderem erro depois de consumir os assentos. Depois que o Fidelity voltou, não havia nenhum bônus para o usuário do cenário.

## Como repetir

No Git Bash, a partir do commit `7c41a6c`, com Docker, `curl` e `jq` instalados:

```bash
export COMPOSE_PROJECT_NAME=imdtravel-baseline-cenarios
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
docker compose down
```

Depois do nome do cenário vêm a probabilidade da falha, a duração da janela em segundos e o número de compras. No cenário `resposta`, a variante da taxa inválida é sorteada a cada requisição, então para comparar com a versão final é bom usar os mesmos argumentos e anotar as variantes que aparecerem nos logs.
