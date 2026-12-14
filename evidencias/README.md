# Parte 3 · Ambiente do experimento

Os comandos usam Python 3.12 ou mais recente, Git e Docker Compose. Rode na raiz do repositório.

```text
git fetch origin --tags
python evidencias/ambiente.py subir BASELINE
python evidencias/ambiente.py parar BASELINE
python evidencias/ambiente.py subir FAULT-TOLERANT
python evidencias/ambiente.py parar FAULT-TOLERANT
```

O comando `subir` compila o código da tag selecionada e usa o Compose da `FAULT-TOLERANT` nas duas versões. As três dependências usam as imagens `:parte2`. Nesta verificação inicial, as quatro falhas começam desligadas. O script espera os serviços ficarem saudáveis, verifica `/health`, o histórico de vendas vazio e o estoque do primeiro voo na data inicial do catálogo. Ao final, imprime o commit da tag e a URL do IMDTravel na porta escolhida pelo Docker.

Cada tag usa um projeto Compose próprio. O comando `parar` remove os containers e o volume de vendas desse projeto. Use-o após testar cada versão para que a próxima execução comece com estoque e histórico novos. Se uma inicialização falhar depois de criar recursos, use o mesmo comando para limpar o projeto da tag.

Se a rede exigir um certificado para instalar as dependências Python, defina `IMDTRAVEL_PIP_CA` com o caminho absoluto do arquivo PEM antes de executar `subir`. O build recebe o certificado pelo segredo `pip_ca`.

## Compras simultâneas

Com cada versão recém-iniciada, rode a carga antes do comando `parar`. Use os mesmos valores de `--compras`, `--concorrencia` e `--timeout` nas duas tags.

```text
python evidencias/compras.py BASELINE --saida nova-carga/baseline/compras.jsonl
python evidencias/compras.py FAULT-TOLERANT --saida nova-carga/fault-tolerant/compras.jsonl
```

Por padrão, o script tenta **120 compras**, com até **4 simultâneas** e espera de **30 s** no cliente. Ele lê os voos e datas do catálogo em execução e distribui as compras em rodízio. Catálogos iguais geram a mesma sequência de pedidos. Cada execução tem um identificador próprio, usado para gerar um `X-Correlation-Id` distinto por compra.

O arquivo JSONL começa com os parâmetros efetivos da execução, seguidos de uma linha por tentativa em ordem de conclusão. Use `numero` para recuperar a ordem planejada. Cada linha de compra traz o pedido, os IDs de correlação, o início relativo à carga, a duração em milissegundos, o código HTTP e o corpo. Quando nenhum código chega, `status_http` fica `null` e `erro` registra o motivo. Escolha um caminho novo a cada rodada.

## Piloto com as quatro falhas

O perfil [falhas-juntas.json](falhas-juntas.json) usa os mesmos valores nas duas tags.

| Falha | Operação | Probabilidade | Janela |
|---|---|---:|---:|
| Tempo | `GET /flight` | 0,35 | 2 s |
| Omissão | `POST /sell` | 0,25 | 4 s |
| Resposta inválida | `GET /convert` | 0,25 | 0 s |
| Crash | `POST /bonus` | 0,35 | 5 s |

A janela de tempo supera a espera de 1,5 s pelo voo com preço em cache. A omissão dura mais que os 2,5 s reservados à chamada de venda. A taxa inválida afeta só a requisição sorteada. A janela curta do Fidelity permite observar várias quedas e recuperações na mesma carga. As probabilidades deixam parte das compras chegar ao `/bonus`, que depende das chamadas anteriores.

Execute cada bloco na mesma máquina, com a configuração padrão do catálogo. Com `--falhas`, o ambiente confere o histórico vazio. A carga faz a primeira chamada ao `/flight` para que a sondagem inicial não abra uma janela de falha antes das compras.

```text
python evidencias/ambiente.py subir BASELINE --falhas
python evidencias/compras.py BASELINE --compras 120 --concorrencia 4 --timeout 30 --saida piloto/BASELINE.jsonl
python -c "import time; time.sleep(5)"
python evidencias/conferir_falhas.py BASELINE piloto/BASELINE.jsonl
python evidencias/ambiente.py parar BASELINE

python evidencias/ambiente.py subir FAULT-TOLERANT --falhas
python evidencias/compras.py FAULT-TOLERANT --compras 120 --concorrencia 4 --timeout 30 --saida piloto/FAULT-TOLERANT.jsonl
python -c "import time; time.sleep(5)"
python evidencias/conferir_falhas.py FAULT-TOLERANT piloto/FAULT-TOLERANT.jsonl
python evidencias/ambiente.py parar FAULT-TOLERANT
```

O JSONL da carga registra as oito variáveis lidas dos containers. Antes de parar cada projeto, `conferir_falhas.py` salva o log completo em `.logs.txt` e o resumo em `.falhas.json`, ao lado do arquivo de compras. Para tempo, resposta inválida e omissão, a conferência exige pelo menos duas compras afetadas por tipo. Para crash, exige duas aberturas de janela do Fidelity ligadas a compras da carga. As retentativas de uma pendência podem disparar janelas distintas com o mesmo `cid`.

O [registro do piloto](piloto/README.md) traz as contagens das duas tags e amostras dos eventos que confirmam cada falha.

## Execução oficial

As execuções da [BASELINE](baseline/README.md) e da [FAULT-TOLERANT](fault-tolerant/README.md) incluem as respostas individuais, os logs completos, o estado final e as métricas calculadas. Depois de coletar os logs e antes de parar o Compose, use `medir.py` para salvar o estado e as métricas a partir do mesmo JSONL de compras.

A [comparação das métricas](comparacao.md) reúne os resultados das duas tags. Os [trechos de log por mecanismo](mecanismos/README.md) apontam os IDs de correlação e os trechos do IMDTravel que explicam os eventos.

O [relatório técnico da Parte 3 em PDF](../Relat%C3%B3rio%20Final.pdf) apresenta o experimento, as métricas e as evidências que ligam cada mecanismo ao código.

## Demonstração gravada

Em 13/12/2026, repetimos a sequência de 120 pedidos em cada versão, com concorrência 4 e o mesmo [perfil de falhas](falhas-juntas.json) da execução de 07/12/2026. Os arquivos abaixo correspondem aos resultados exibidos no [vídeo da apresentação](https://www.youtube.com/watch?v=cNSD7N4E2oI).

| Versão | Pedidos e respostas | Estoque, vendas e pontos | Ocorrências de falha |
|---|---|---|---|
| BASELINE | [Compras](demonstracao/baseline/compras.jsonl) | [Estado final](demonstracao/baseline/compras.estado.json) | [Resumo](demonstracao/baseline/compras.falhas.json) |
| FAULT-TOLERANT | [Compras](demonstracao/fault-tolerant/compras.jsonl) | [Estado final](demonstracao/fault-tolerant/compras.estado.json) | [Resumo](demonstracao/fault-tolerant/compras.falhas.json) |

| Versão | Dados da execução | Vendas confirmadas | p95 | Respostas acima de 5 s | Assentos sem registro de venda |
|---|---|---:|---:|---:|---:|
| BASELINE | [Métricas](demonstracao/baseline/compras.metricas.json) · [Logs](demonstracao/baseline/compras.logs.txt) | 13 | 6,030 s | 38 | 105 |
| FAULT-TOLERANT | [Métricas](demonstracao/fault-tolerant/compras.metricas.json) · [Logs](demonstracao/fault-tolerant/compras.logs.txt) | 4 | 2,512 s | 0 | 6 |

Na FAULT-TOLERANT, as 110 respostas HTTP 500 correspondem a recusas do disjuntor de venda. O evento `circuit.rejected` aparece no log com a operação `airlineshub.sell`, por exemplo no pedido `parte3-be45d1be8410-0011`. Essas recusas reduziram a espera e limitaram o número de pedidos que chegaram à venda. Dos dez assentos consumidos, quatro tiveram venda confirmada e seis ficaram com resultado incerto após a omissão da confirmação.

### Pedidos mostrados na demonstração

O campo `cid` identifica a compra nas respostas e nos logs. Em `/sales`, o mesmo valor aparece em `correlationId`. Os números abaixo são os últimos quatro dígitos desse identificador em cada versão.

| Versão | Pedido | Evidência |
|---|---|---|
| BASELINE | [0019](demonstracao/baseline/compras.jsonl#L20) | O Exchange [enviou taxa zero](demonstracao/baseline/compras.logs.txt#L230). A compra retornou 201 e o sistema [registrou US$ 424,00 por R$ 0,00](demonstracao/baseline/compras.estado.json#L35-L44). |
| FAULT-TOLERANT | [0002](demonstracao/fault-tolerant/compras.jsonl#L3) | A aplicação [rejeitou a taxa zero e recuperou a cotação de 5,5121](demonstracao/fault-tolerant/compras.logs.txt#L147-L148). |
| FAULT-TOLERANT | [0004](demonstracao/fault-tolerant/compras.jsonl#L6) | A [espera pela confirmação expirou](demonstracao/fault-tolerant/compras.logs.txt#L312) e o cliente recebeu 200 com estado `unknown`. |
| FAULT-TOLERANT | [0022](demonstracao/fault-tolerant/compras.jsonl#L85) | A consulta de voo atrasou e o sistema [recuperou o preço do cache](demonstracao/fault-tolerant/compras.logs.txt#L490). |
| FAULT-TOLERANT | [0011](demonstracao/fault-tolerant/compras.jsonl#L11) | O [disjuntor recusou a venda](demonstracao/fault-tolerant/compras.logs.txt#L360) e a compra terminou com 500. |
| FAULT-TOLERANT | [0003](demonstracao/fault-tolerant/compras.jsonl#L2) | O cliente recebeu 201 com [bônus pendente](demonstracao/fault-tolerant/compras.logs.txt#L79-L80). O processo de entrega [creditou 510 pontos](demonstracao/fault-tolerant/compras.logs.txt#L1286). |
