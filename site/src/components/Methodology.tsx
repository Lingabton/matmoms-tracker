export function Methodology() {
  return (
    <div className="section-block reveal" id="metod">
      <div className="section-header">
        <h2>Metod</h2>
        <p>Transparent datainsamling och kvalitetskontroll</p>
      </div>

      <div className="method-grid">
        <div className="method-item">
          <h4>Datainsamling</h4>
          <p>
            Priser samlas in dagligen från ICA, Coop och Willys via deras
            produkt-API:er. 419 livsmedel i 33 butiker över 9 städer.
            Trippelkontroll på matchning: storlek (±15%), varumärke och variant
            (eko/laktosfri) måste stämma.
          </p>
        </div>
        <div className="method-item">
          <h4>Kvalitetskontroll</h4>
          <p>
            Automatisk outlier-detektion flaggar priser som avviker mer än
            80% från produktmedianen. Prisexempel kräver verifierad matchning
            från alla tre kedjor med max 60% prisspridning.
          </p>
        </div>
        <div className="method-item">
          <h4>Prishistorik</h4>
          <p>
            Vi sparar dagliga priser per produkt och kedja sedan mars 2026.
            Prishistoriken visar trender och säsongsvariationer.
            Data inkluderar uppföljning av momssänkningen (12% &rarr; 6%, 1 april 2026).
          </p>
        </div>
        <div className="method-item">
          <h4>Begränsningar</h4>
          <p>
            Kedjornas sökmotorer returnerar inte alltid rätt produkt.
            Strikt matchning minimerar felkällor men sänker träffsäkerheten.
            Vi granskar historiken i efterhand och utesluter observationer där
            fel vara matchats (t.ex. annan fetthalt, annat varumärke eller en
            helt annan produkt). Priserna kommer från kedjornas e-handel, som
            kan skilja sig från priset i butik.
          </p>
        </div>
        <div className="method-item">
          <h4>Genomslag av momssänkningen</h4>
          <p>
            Vi jämför samma vara i samma butik före (30–31 mars) och efter
            momssänkningen. Kampanjpriser och felmatchningar räknas inte med,
            och prisändringar över 40&nbsp;% utesluts eftersom de nästan alltid
            beror på att fel vara matchats. Vi redovisar två siffror: de första
            två veckorna (1–14 april), då inflationen inte hunnit påverka, och
            genomslaget sedan mars, som inte är inflationsjusterat. Stigande
            priser av andra skäl gör att den siffran snarare underskattar
            genomslaget. Osäkerhetsintervallen (95&nbsp;%) bygger på
            bootstrap över produkter.
          </p>
        </div>

        <div className="formula-block">
{`Genomslag av momssänkningen (metod v2, december 2026):
genomslag = medel( ln(nytt pris / baslinjepris) ) / ln(1,06 / 1,12)
där ln(1,06/1,12) ≈ −5,5 % = förväntad prisförändring vid fullt genomslag
100 % = hela momssänkningen har nått kunden, 0 % = inget av den`}
        </div>
      </div>
    </div>
  );
}
