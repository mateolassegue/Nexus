# Procédure Traitement Commandes & Brouillons Odoo 18

1. Extraire du mail entrant : nom du client, référence commande externe, liste des lignes (`sku`, `quantite`, `prix_attendu`), et échéance souhaitée.
2. Vérifier chaque SKU et le MOQ dans la grille tarifaire 2026.
3. Si une quantité est inférieure au MOQ, signaler une alerte `A_VALIDER_MOQ` dans la note interne Odoo.
4. Créer exclusivement un **brouillon de devis (`sale.order` état `draft`)** : aucune confirmation automatique sans validation humaine ADV.
5. Rédiger la réponse mail en français professionnel en rappelant les délais standards et la référence interne.
