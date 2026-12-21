# Guide Interne CEM & Normes Industrielles (EN 61000-6-2 / EN 61000-6-4)

- Immunité ESD (EN 61000-4-2) : ±4 kV contact, ±8 kV air. Prévoir diodes TVS type USBLC6 ou PESD5V0 sur chaque connecteur externe.
- Transitoires rapides en salves (EFT, EN 61000-4-4) : ±2 kV sur lignes d'alimentation DC, ±1 kV sur bus terrain blindés.
- Ondes de choc (Surge, EN 61000-4-5) : ±1 kV mode différentiel, ±2 kV mode commun sur alimentation 24 V DC.
- Plan de masse : conserver un plan de masse continu sous les signaux horloges (> 25 MHz) et isoler la zone puissance par fente mécanique si courant > 5 A.
- Filtrage alimentation 24 V : inductance de mode commun 10 mH + condensateur 47 µF faible ESR + varistance 30 V.
