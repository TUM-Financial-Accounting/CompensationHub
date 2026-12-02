import datetime as dt

from app import reports


def test_amounts_are_read_as_printed_and_converted_to_keur():
    assert reports.amount("1.528", "T€") == 1528
    assert reports.amount("26 + 1.528", "T€") == 1554           # several lines, summed
    assert reports.amount("82 + 154 + –255", "T€") == -19       # en dash minus
    assert reports.amount("4.440.000 €", "T€") == 4440           # unit after the number wins
    assert reports.amount("0,5", "Mio. €") == 500
    assert reports.amount("1,234.5", "€ thousand") == 1234.5     # English notation
    assert reports.amount("(255)", "€ thousand") == -255
    assert reports.amount("–", "T€") == 0                        # a dash: nothing paid
    assert reports.amount(None, "T€") is None                    # not given
    assert reports.amount(1200, "T€") == 1200
    assert reports.amount("2.925.000", "€") == 2925               # a mark used twice groups
    assert reports.amount("1.683a", "T€") == 1683                # footnote mark
    assert reports.amount("n.a.", "T€") is None
    assert reports.amount("31,6 %", "T€") is None                # a share, not an amount
    assert reports.amount("1 674", "Tsd. €") == 1674                  # space groups thousands
    assert reports.amount("3.160", "T€") == 3160 and reports.amount("3,160", "€ t.") == 3160
    assert reports.amount("1.234,5", "T€") == 1234.5

def test_days_count_the_board_time_inside_the_fiscal_year():
    dec, sep = dt.date(2025, 12, 31), dt.date(2025, 9, 30)
    assert reports.days(None, None, dec) == 365
    assert reports.days("2025-02-01", None, dec) == 334
    assert reports.days(None, "2024-04-25", dec) == 0                 # left before the year
    assert reports.days(None, None, sep) == 365                       # Oct 2024 – Sep 2025
    assert reports.days("2024-11-01", None, sep) == 334


def test_table_lines_are_summed_by_kind_into_the_panel_components():
    sap = {"lines": [["Jahresgrundgehalt", "1.200", "1.100", "fixed"],
                     ["Nebenleistungen", "15", "15", "fringe"],
                     ["Versorgungsbezogene Zusagen", "360", "330", "pension"],
                     ["Summe erfolgsunabhängige Vergütung", "1.575", "1.445", "subtotal"],
                     ["STI Non-Deferral (80 %)", "2.950", "2.706", "sti"],
                     ["STI Deferral I (10 %)", "369", "338", "sti_deferred"],
                     ["STI Deferral II (10 %)", "369", "338", "sti_deferred"],
                     ["LTI 2020 – Tranche 2022", "10.982", None, "lti"],
                     ["LTI 2020 – Tranche 2020", None, "581", "lti"],
                     ["LTI 2020 – Tranche 2021", "0", "13.573", "lti"],
                     ["Gesamtvergütung", "16.244", "18.983", "total"]],
           "lti_granted": ["5.588", "4.440"]}
    now = reports.components(sap, 0, "T€")
    assert (now["fixed"], now["other"], now["sti"], now["mti"], now["lti"]) == (1200, 375, 2950, 738, 5588)
    assert now["lti_owed"] == 10982 and reports.close(now["lines"], now["total_owed"])
    before = reports.components(sap, 1, "T€")
    assert before["lti"] == 4440 and reports.close(before["lines"], 18983)


def test_a_pension_line_below_the_total_is_pension_not_other():
    basf = {"lines": [["Festvergütung", "2.000", "1.683", "fixed"],
                      ["Short-Term-Incentive 2025", "1.420", "–", "sti"],
                      ["Summe gewährte und geschuldete Vergütung", "3.420", "1.683", "total"],
                      ["Altersversorgungsbeitrag", "600", "505", "pension"]]}
    got = reports.components(basf, 0, "T€")
    assert (got["other"], got["pension"]) == (0, 600) and reports.close(got["lines"], 3420)


def test_the_pages_with_pay_tables_are_chosen_within_the_budget():
    table = ("Gewährte und geschuldete Vergütung Tsd. € Festvergütung 1.200 Nebenleistungen 15 "
             "Short-Term-Incentive 2.950 Long-Term-Incentive 5.588 Versorgungsaufwand 360 ") * 3
    prose = "Der Aufsichtsrat hat im Geschäftsjahr fünfmal getagt. " * 40
    board = "Aufsichtsratsmitglied Sitzungsgeld 5 Ausschussvorsitz 10 " * 10
    chosen = reports.select([prose, table, board, table, prose], budget=2 * reports.size(table))
    assert chosen == [1, 3]
    # with room left, a page between two chosen ones is read too: a table over three pages
    assert reports.select([prose, table, board, table, prose], budget=10**6)[:3] == [1, 2, 3]


def test_the_unit_follows_the_size_of_the_base_salaries():
    def read(unit, *salaries):
        return {"unit": unit, "executives": [{"lines": [["Festvergütung", s, None, "fixed"]]}
                                             for s in salaries]}
    assert reports.sizing(read("b", "2.200.000", "1.175.000")) == "€"     # adidas 2025: unit 'b'
    assert reports.sizing(read("Tsd. €", "1.200")) == "Tsd. €"
    assert reports.sizing(read("€", "3.800")) == "T€"


def test_garbled_digits_send_the_pages_as_images():
    eon = "Vergütung im Geschäftsjahr 2%25 gemäß § 1%2 AktG " * 5          # E.ON 2025's text layer
    assert reports.garbled([eon], [0]) and not reports.garbled(
        ["Gewährte und geschuldete Vergütung Tsd. € Festvergütung 1.200 Anteil 31,6 % 2025 "
         "Nebenleistungen 15 Short-Term-Incentive 2.950 Long-Term-Incentive 5.588"], [0])
    glyphs = "Geschäftsjahr /two.tf/zero.tf/two.tf/five.tf gemäß § )/six.tf/two.tf AktG"   # E.ON 2025
    assert reports.garbled([glyphs], [0])
    scrambled = "ClohAp_lasnoha 4-- 4-- J_?_hf_cmnoha_hohAmihmnca_>_tsa_ 316. 316 " * 3  # Beiersdorf
    assert reports.garbled([scrambled], [0])


def test_a_heading_that_carries_the_sum_of_its_items_is_not_counted_twice():
    dhl = {"lines": [["Grundgehalt", "1.500.000", None, "fixed"],
                     ["Nebenleistungen", "33.927", None, "fringe"],
                     ["Jahreserfolgsvergütung: einjähriger Anteil", "609.271", None, "sti"],
                     ["Mehrjährige variable Vergütung", "1.722.112", None, "lti"],   # heading
                     ["Jahreserfolgsvergütung: Deferral 2022", "427.754", None, "sti"],
                     ["LTIP- Tranche 2019", "1.294.358", None, "lti"],
                     ["Gesamtvergütung", "3.865.310", None, "total"]]}
    got = reports.components(dhl, 0, "€")
    assert reports.close(got["lines"], got["total_owed"]) and round(got["lti_owed"]) == 1294


def test_a_deduction_the_total_leaves_out_is_not_counted():
    # Volkswagen 2025: a pay waiver shown under the items but not in the total, pension below
    antlitz = {"lines": [["Grundgehalt", "1.500.000,00", None, "fixed"],
                         ["Nebenleistungen", "187.061,00", None, "fringe"],
                         ["Summe", "1.687.061,00", None, "subtotal"],
                         ["Jahresbonus", "1.716.000,00", None, "sti"],
                         ["LTI (Performance-Share-Plan) 2021 – 2024", "1.672.278,19", None, "lti"],
                         ["Abzugsbetrag Vergütungsverzicht", "– 537.710,60", None, "one_time"],
                         ["Summe gewährte und geschuldete Vergütung", "5.075.339,19", None, "total"],
                         ["Versorgungsaufwendungen", "607.886,00", None, "pension"]]}
    got = reports.components(antlitz, 0, "€")
    assert (round(got["other"]), got["one_time"], round(got["pension"])) == (187, 0, 608)
    # the waiver read as a total line: the total is the one the lines add up to
    antlitz["lines"][5][3] = "total"
    got = reports.components(antlitz, 0, "€")
    assert round(got["total_owed"]) == 5075 and reports.close(got["lines"], got["total_owed"])


def test_a_kind_the_prompt_does_not_name_counts_by_its_prefix():
    telekom = {"lines": [["Grundvergütung", "1.100.000 €", None, "fixed"],
                         ["STI", "1.154.400 €", None, "sti"],
                         ["Deferral", "100.000 €", None, "sti_deferred"],
                         ["übertragene Matching Shares", "719.902 €", None, "lti_deferred"],
                         ["Gesamtvergütung", "3.074.302 €", None, "total"]]}
    got = reports.components(telekom, 0, "€")
    assert (got["sti"], got["mti"], round(got["lti_owed"])) == (1154.4, 100, 720)


def test_a_grant_value_must_fit_the_base_salary():
    assert reports.plausible(3_600_000, 3_800) == 3_600     # € read as T€ (Deutsche Bank 2025)
    assert reports.plausible(13_246, 1_674) is None         # shares (Commerzbank 2025)
    assert reports.plausible(5_588, 1_200) == 5_588 and reports.plausible(0, 1_000) == 0


def test_the_printed_title_corrects_the_role():
    deputy = "Stellv. Vorsitzender, Segment Firmenkunden"                   # Commerzbank 2025: not the CFO
    assert reports.DEPUTY.search(deputy) and not reports.FINANCE.search(deputy)
    assert reports.FINANCE.search("Stellvertretender Vorstandsvorsitzender, Chief Financial Officer")
    assert reports.FINANCE.search("Group Finance and Controlling")            # Continental 2025: the CFO
    assert not reports.FINANCE.search("Chief Compliance und Anti-Financial Crime Officer")
