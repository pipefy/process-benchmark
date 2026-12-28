# Purchase requests

Build a Pipefy process for purchase requests.

- Use these phases, in this order: Request, Approval, Purchase, Received. Received is the final phase.
- The start form asks for the item, the quantity, the purchase amount, the cost center and the reason for the purchase. All are required.
- A new request above 5,000.00 goes to Approval by itself. A request of 5,000.00 or less goes to Purchase by itself.
- In Approval, the director chooses Approved or Rejected. An approved request goes to Purchase by itself.
- A rejection needs a written reason. While the reason is empty, the card stays in Approval. With the decision and the reason filled, in any order, the card returns to Request by itself.
- After a rejection, the requester fixes the request and moves the card to Approval by hand.
- In Purchase, the buyer fills in the supplier and the order number. When the item arrives, the buyer moves the card to Received by hand.
- Do not use AI agents, integrations or e-mails.
