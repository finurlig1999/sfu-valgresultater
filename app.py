import streamlit as st
import pandas as pd
import paramiko
import json
from collections import defaultdict

st.set_page_config(
    page_title="SFU – KV25 & RV25 – Kandidatoverblik",
    page_icon="🗳️",
    layout="wide",
)

# *** KONFIG ***
SFTP_HOST = "data.valg.dk"
SFTP_PORT = 22
SFTP_USER = "Valg"
SFTP_PASS = "Valg"

DATA_ROOT = "data"          # roden du har set på SFTP
CSV_FIL = "kandidater.csv"  # din CSV-fil med Valgart, Bogstavbetegnelse, Kommune/Region, Kommunekode, Kandidat, Kandidat-ID


def _lav_sftp_forbindelse():
    transport = paramiko.Transport((SFTP_HOST, SFTP_PORT))
    transport.connect(username=SFTP_USER, password=SFTP_PASS)
    sftp = paramiko.SFTPClient.from_transport(transport)
    return sftp, transport


def _find_valgmapper():
    """
    Finder kommunalvalg- og regionsrådsvalg-mapperne under /data.
    Returnerer dict: {"kv": "kommunalvalg-...", "rv": "regionsrådsvalg-..."}
    """
    sftp, transport = _lav_sftp_forbindelse()
    try:
        entries = sftp.listdir(DATA_ROOT)
    finally:
        sftp.close()
        transport.close()

    kv_dir = None
    rv_dir = None

    for e in entries:
        lower = e.lower()
        if lower.startswith("kommunalvalg"):
            kv_dir = e
        elif lower.startswith("regionsrådsvalg"):
            rv_dir = e

    return {"kv": kv_dir, "rv": rv_dir}


@st.cache_data(show_spinner=True)
def hent_resultater():
    """
    Læser din CSV + henter data fra både KV- og RV-mappen
    og returnerer én samlet tabel med alle kandidater.
    """

    # 1. Læs kandidater fra CSV
    kandidater = pd.read_csv(
        CSV_FIL,
        dtype={"Kommunekode": str, "Kandidat-ID": str, "Valgart": str},
    )

    # Find hvilke valgmapper vi har
    valgmapper = _find_valgmapper()
    kv_dir = valgmapper["kv"]
    rv_dir = valgmapper["rv"]

    # Forbind til SFTP én gang
    sftp, transport = _lav_sftp_forbindelse()

    # Datastrukturer per valgtype
    sf_stemmer = {"kv": defaultdict(int), "rv": defaultdict(int)}           # type -> kommune -> stemmer
    sf_mandater = {"kv": defaultdict(int), "rv": defaultdict(int)}         # type -> kommune -> mandater
    personlige_stemmer = {"kv": defaultdict(int), "rv": defaultdict(int)}  # type -> kandidatId -> stemmer
    personligt_valgte = {"kv": set(), "rv": set()}                         # type -> set(kandidatId)
    stedfortraedere = {"kv": {}, "rv": {}}                                 # type -> kandidatId -> stedf.nr
    resultatart = {"kv": {}, "rv": {}}                                     # type -> kommune -> resultatart

    # Hjælpe-funktion til at læse én valgmappe (KV eller RV)
    def læs_valgmappe(valgtype: str, subdir: str):
        if not subdir:
            return

        valg_root = f"{DATA_ROOT}/{subdir}"
        valgresultat_dir = f"{valg_root}/Valgresultater"
        mandat_dir = f"{valg_root}/Mandatfordeling"

        # Valgresultater
        try:
            files_valgres = sftp.listdir(valgresultat_dir)
        except IOError:
            # Ingen resultater endnu for den type → så lader vi bare være
            return

        for fname in files_valgres:
            path = f"{valgresultat_dir}/{fname}"
            with sftp.open(path, "r") as f:
                data = json.load(f)

            kommune_kode = str(data["Kommunekode"])
            kandidatlister = data.get("Kandidatlister") or []

            for liste in kandidatlister:
                bogstav = liste.get("Bogstavbetegnelse")
                if bogstav != "F":  # kun SF
                    continue

                # SF-stemmer i alt
                sf_stemmer[valgtype][kommune_kode] += liste.get("Stemmer", 0)

                # Personlige stemmer
                kandidater_liste = liste.get("Kandidater") or []
                for k in kandidater_liste:
                    kandidat_id = k["Id"]
                    stemmer = k.get("Stemmer", 0)
                    personlige_stemmer[valgtype][kandidat_id] += stemmer

        # Mandatfordeling
        try:
            files_mandat = sftp.listdir(mandat_dir)
        except IOError:
            return

        for fname in files_mandat:
            path = f"{mandat_dir}/{fname}"
            with sftp.open(path, "r") as f:
                data = json.load(f)

            kommune_kode = str(data["Kommunekode"])
            resultatart[valgtype][kommune_kode] = data.get("Resultatart")

            # SF-mandater
            for lm in data.get("ListeMandater") or []:
                if lm.get("Bogstavbetegnelse") == "F" and lm.get("Nummer") is not None:
                    sf_mandater[valgtype][kommune_kode] += 1

            # Personlige mandater
            for pm in data.get("PersonligeMandater") or []:
                if pm.get("Bogstavbetegnelse") == "F":
                    personligt_valgte[valgtype].add(pm["KandidatId"])

            # Stedfortrædere
            for kl in data.get("Kandidatliste") or []:
                if kl.get("Bogstavbetegnelse") != "F":
                    continue
                for stf in kl.get("Stedfortrædere") or []:
                    stedfortraedere[valgtype][stf["KandidatId"]] = stf.get("Nummer")

    # Læs kommunalvalg (kv) + regionsrådsvalg (rv), hvis mapperne findes
    if kv_dir:
        læs_valgmappe("kv", kv_dir)
    if rv_dir:
        læs_valgmappe("rv", rv_dir)

    # færdig med SFTP
    sftp.close()
    transport.close()

    # 2. Byg samlet DataFrame med én række per kandidat i din CSV
    rows = []

    for _, row in kandidater.iterrows():
        kommune_kode = str(row["Kommunekode"])
        kandidat_id = str(row["Kandidat-ID"])

        # Find valgtype automatisk ud fra hvor kandidat-id faktisk findes
        if (
            kandidat_id in personlige_stemmer["kv"]
            or kandidat_id in personligt_valgte["kv"]
            or kandidat_id in stedfortraedere["kv"]
        ):
            valgtype = "kv"
        elif (
            kandidat_id in personlige_stemmer["rv"]
            or kandidat_id in personligt_valgte["rv"]
            or kandidat_id in stedfortraedere["rv"]
        ):
            valgtype = "rv"
        else:
            valgtype = None  # ingen data endnu

        if valgtype is None:
            sf_stem = 0
            sf_mand = 0
            pers = 0
            res_art = None
            valgt_status = "Nej"
            stedf_nr = None
        else:
            sf_stem = sf_stemmer[valgtype].get(kommune_kode, 0)
            sf_mand = sf_mandater[valgtype].get(kommune_kode, 0)
            pers = personlige_stemmer[valgtype].get(kandidat_id, 0)
            res_art = resultatart[valgtype].get(kommune_kode)

            if kandidat_id in personligt_valgte[valgtype]:
                valgt_status = "Ja – personligt mandat"
            else:
                valgt_status = "Nej"

            stedf_nr = stedfortraedere[valgtype].get(kandidat_id)

        rows.append(
            {
                "Valgart": row.get("Valgart", ""),
                "Kommune/Region": row["Kommune/Region"],
                "Kommunekode": kommune_kode,
                "Kandidat": row["Kandidat"],
                "Kandidat-ID": kandidat_id,
                "Resultatart": res_art,
                "SF-stemmer i alt (valget/området)": sf_stem,
                "SF-mandater": sf_mand,
                "Personlige stemmer": pers,
                "Valgt": valgt_status,
                "Stedfortræder Nr.": stedf_nr,
            }
        )

    df = pd.DataFrame(rows)
    return df


def main():
    st.title("🗳️ SFU – KV25 & RV25 – kandidater")

    st.markdown(
        """
        Denne side viser **alle dine kandidater** fra KV25 og RV25  
        med live-tal fra `data.valg.dk` for SF (liste F).

        • **Personlige stemmer**  
        • Om de er **valgt** (personligt mandat)  
        • Evt. **stedfortrædernummer**  
        • Samlede SF-stemmer og SF-mandater i den relevante kommune/region
        """
    )

    df = hent_resultater()

    if df.empty:
        st.warning(
            "Ingen kandidater kunne matches. "
            "Tjek at 'kandidater.csv' ligger i samme mappe som app.py, "
            "og at 'Kandidat-ID' matcher data.valg.dk."
        )
        return

    # Sortér pænt: KV før RV (alfabetisk på Valgart), kommunekode stigende, personlige stemmer faldende
    df_vis = df.sort_values(
        ["Valgart", "Kommunekode", "Personlige stemmer"],
        ascending=[True, True, False],
    )

    # Lidt opsummering øverst
    total_kandidater = len(df_vis)
    total_valgte = (df_vis["Valgt"].str.startswith("Ja")).sum()

    col1, col2 = st.columns(2)
    with col1:
        st.metric("Antal kandidater", total_kandidater)
    with col2:
        st.metric("Valgte (personligt mandat)", total_valgte)

    st.subheader("Kandidatliste")

    st.dataframe(
        df_vis[
            [
                "Valgart",
                "Kommune/Region",
                "Kandidat",
                "Personlige stemmer",
                "Valgt",
                "Stedfortræder Nr.",
                "SF-stemmer i alt (valget/området)",
                "SF-mandater",
                "Resultatart",
            ]
        ],
        use_container_width=True,
    )


if __name__ == "__main__":
    main()
