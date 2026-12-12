"""Local app for buying/extending Fortnite Crew — no Discord needed.

Run it on your own PC (residential connection recommended; Microsoft
can block the final checkout step from datacenter/cloud IPs with a
403 cross-border risk check).

GUI (default):
    python local_app.py

CLI:
    python local_app.py --cli

The WLID is held only in memory for one run, never stored or logged.
Only dependency: requests (see crew_api.py).
"""

from __future__ import annotations

import argparse
import getpass
import os
import threading

from crew_api import (
    CrewApiError,
    MicrosoftCrewClient,
    PurchasePlan,
    PurchaseResult,
    parse_region,
    parse_times,
)


def _format_plan(plan: PurchasePlan) -> str:
    total = plan.price * plan.times
    return (
        f"Region: {plan.region.code}\n"
        f"Price per month: {plan.price:.2f} {plan.currency}\n"
        f"Times to buy: {plan.times}\n"
        f"Total to charge: {total:.2f} {plan.currency}\n"
        f"Balance now: {plan.balance_before:.2f} {plan.currency}\n"
        f"Balance after: {plan.balance_before - total:.2f} {plan.currency}"
    )


def _format_result(result: PurchaseResult, total: int) -> str:
    lines = [
        f"✅ Purchase {result.index}/{total} done — "
        f"charged {result.charged:.2f} {result.currency}"
        + (f", order {result.short_order_id}" if result.short_order_id else "")
    ]
    if result.balance_after is not None:
        lines.append(
            f"Remaining balance: {result.balance_after:.2f} {result.currency}"
        )
    if result.expiry:
        lines.append(f"Crew expiry now: {result.expiry}")
    return "\n".join(lines)


def run_cli() -> int:
    print("Fortnite Crew — local app (CLI)")
    print("WLID is used in memory only and never stored.\n")
    wlid = getpass.getpass("Paste WLID (hidden): ").strip()
    region_text = input("Region TR or AR [TR]: ").strip() or "TR"
    times_text = input("Times to buy 1-10 [1]: ").strip() or "1"
    proxy = os.getenv("PROXY_URL", "").strip() or None
    try:
        region = parse_region(region_text)
        times = parse_times(times_text)
        client = MicrosoftCrewClient(
            wlid,
            allow_constructed_template=False,
            proxy_url=proxy,
        )
        print("\nChecking WLID, balance and price…")
        plan = client.prepare(region, times)
        print("\n" + _format_plan(plan))
        answer = input("\nCharge this amount? Type YES to continue: ").strip()
        if answer != "YES":
            print("Cancelled. Nothing was charged.")
            return 0
        report = client.buy_multiple(
            region, times,
            on_result=lambda r: print(_format_result(r, times)),
        )
    except CrewApiError as exc:
        print(f"\n❌ {exc}")
        return 1
    done = len(report.results)
    print(f"\nFinished: {done}/{times} purchase(s) completed.")
    if report.stopped_reason:
        print(f"Stopped early: {report.stopped_reason}")
    return 0 if done == times else 1


def run_gui() -> int:
    import tkinter as tk
    from tkinter import messagebox, ttk

    root = tk.Tk()
    root.title("Fortnite Crew — Local App")
    root.geometry("560x620")
    root.minsize(480, 540)

    pad = {"padx": 12, "pady": 6}
    ttk.Label(
        root,
        text="Buy / extend Fortnite Crew with Microsoft balance.\n"
             "Run on your own PC (residential connection). "
             "WLID is never stored.",
        wraplength=520,
    ).pack(anchor="w", **pad)

    ttk.Label(root, text="WLID").pack(anchor="w", padx=12)
    wlid_entry = ttk.Entry(root, show="•")
    wlid_entry.pack(fill="x", padx=12)

    row = ttk.Frame(root)
    row.pack(fill="x", **pad)
    ttk.Label(row, text="Region").pack(side="left")
    region_box = ttk.Combobox(row, values=["TR", "AR"], width=8,
                              state="readonly")
    region_box.set("TR")
    region_box.pack(side="left", padx=8)
    ttk.Label(row, text="Times to buy (1-10)").pack(side="left", padx=(16, 0))
    times_var = tk.StringVar(value="1")
    ttk.Spinbox(row, from_=1, to=10, width=6,
                textvariable=times_var).pack(side="left", padx=8)

    ttk.Label(root, text="Proxy URL (optional, leave empty normally)"
              ).pack(anchor="w", padx=12)
    proxy_entry = ttk.Entry(root)
    proxy_entry.pack(fill="x", padx=12)
    if os.getenv("PROXY_URL"):
        proxy_entry.insert(0, os.environ["PROXY_URL"])

    log = tk.Text(root, height=16, wrap="word", state="disabled")
    log.pack(fill="both", expand=True, padx=12, pady=8)

    state: dict = {"client": None, "plan": None, "busy": False}

    def write(message: str) -> None:
        def _write() -> None:
            log.configure(state="normal")
            log.insert("end", message + "\n")
            log.see("end")
            log.configure(state="disabled")
        root.after(0, _write)

    def set_busy(busy: bool) -> None:
        state["busy"] = busy
        check_btn.configure(state="disabled" if busy else "normal")
        buy_btn.configure(
            state="normal" if (not busy and state["plan"]) else "disabled"
        )

    def make_client() -> MicrosoftCrewClient:
        return MicrosoftCrewClient(
            wlid_entry.get().strip(),
            allow_constructed_template=False,
            proxy_url=proxy_entry.get().strip() or None,
        )

    def do_check() -> None:
        if state["busy"]:
            return
        state["plan"] = None
        set_busy(True)
        write("Checking WLID, balance and price…")

        def work() -> None:
            try:
                region = parse_region(region_box.get())
                times = parse_times(times_var.get())
                client = make_client()
                plan = client.prepare(region, times)
            except CrewApiError as exc:
                write(f"❌ {exc}")
            except Exception:
                write("❌ Unexpected error while checking. "
                      "Nothing was charged.")
            else:
                state["client"] = client
                state["plan"] = plan
                write("✅ Ready:\n" + _format_plan(plan))
                write("Press “Buy now” to charge.")
            finally:
                root.after(0, lambda: set_busy(False))

        threading.Thread(target=work, daemon=True).start()

    def do_buy() -> None:
        plan = state["plan"]
        client = state["client"]
        if state["busy"] or not plan or not client:
            return
        total = plan.price * plan.times
        if not messagebox.askyesno(
            "Confirm purchase",
            f"Charge {total:.2f} {plan.currency} "
            f"({plan.times} × {plan.price:.2f} {plan.currency}) "
            f"from the Microsoft balance?",
        ):
            write("Cancelled. Nothing was charged.")
            return
        set_busy(True)
        write("Purchasing… do not close the app.")

        def work() -> None:
            try:
                report = client.buy_multiple(
                    plan.region, plan.times,
                    on_result=lambda r: write(_format_result(r, plan.times)),
                )
            except CrewApiError as exc:
                write(f"❌ {exc}")
                write("Check the balance before retrying — "
                      "do not run it again blindly.")
            except Exception:
                write("❌ Unexpected error. Nothing was confirmed — "
                      "check the balance/subscription before retrying.")
            else:
                done = len(report.results)
                write(f"Finished: {done}/{plan.times} "
                      "purchase(s) completed.")
                if report.stopped_reason:
                    write(f"Stopped early: {report.stopped_reason}")
            finally:
                state["plan"] = None
                state["client"] = None
                root.after(0, lambda: set_busy(False))
                root.after(0, lambda: wlid_entry.delete(0, "end"))

        threading.Thread(target=work, daemon=True).start()

    buttons = ttk.Frame(root)
    buttons.pack(fill="x", padx=12, pady=(0, 12))
    check_btn = ttk.Button(buttons, text="Check balance & price",
                           command=do_check)
    check_btn.pack(side="left")
    buy_btn = ttk.Button(buttons, text="Buy now", command=do_buy,
                         state="disabled")
    buy_btn.pack(side="left", padx=8)

    root.mainloop()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", action="store_true",
                        help="run in the terminal instead of the GUI")
    args = parser.parse_args()
    return run_cli() if args.cli else run_gui()


if __name__ == "__main__":
    raise SystemExit(main())
