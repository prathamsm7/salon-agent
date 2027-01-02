import Link from "next/link";

export function ReceptionHeader({ walletBalance }: { walletBalance: number | null }) {
  const amount = walletBalance === null
    ? "Checking…"
    : `₹${walletBalance.toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
  return (
    <header className="kk-chat-nav">
      <Link href="/" className="kk-brand" aria-label="Kesh Kala home">
        <span className="kk-mark">क</span>
        <span>
          <span className="kk-brand-name">Kesh Kala</span>
          <span className="kk-brand-sub">Salon · Grooming · Care</span>
        </span>
      </Link>
      <span className="kk-topbar-account">
        <span className="kk-wallet-label" aria-label={`Salon wallet balance ${amount}`}>
          <span aria-hidden="true">◉</span>
          <span><small>Salon wallet</small><strong>{amount}</strong></span>
        </span>
        <span className="kk-topbar-note">YOUR PERSONAL SALON ASSISTANT</span>
      </span>
    </header>
  );
}
