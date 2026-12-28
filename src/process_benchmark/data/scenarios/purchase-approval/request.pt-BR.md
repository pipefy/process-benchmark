# Pedidos de compra

Monte um processo no Pipefy para pedidos de compra.

- Use estas fases, nesta ordem: Solicitação, Aprovação, Compra, Recebido. Recebido é a fase final.
- O formulário inicial pede o item, a quantidade, o valor da compra, o centro de custo e o motivo da compra. Todos são obrigatórios.
- Um pedido novo acima de 5.000,00 vai sozinho para Aprovação. Um pedido de 5.000,00 ou menos vai sozinho para Compra.
- Em Aprovação, o diretor escolhe Aprovado ou Reprovado. Um pedido aprovado vai sozinho para Compra.
- A reprovação exige um motivo escrito. Enquanto o motivo estiver vazio, o card fica em Aprovação. Com a decisão e o motivo preenchidos, em qualquer ordem, o card volta sozinho para Solicitação.
- Depois de uma reprovação, o solicitante corrige o pedido e move o card para Aprovação à mão.
- Em Compra, o comprador preenche o fornecedor e o número do pedido. Quando o item chega, o comprador move o card para Recebido à mão.
- Não use agentes de IA, integrações nem e-mails.
