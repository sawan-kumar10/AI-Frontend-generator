interface CardProps {
  title: string;
  children: React.ReactNode;
}
export function Card(props: CardProps) {
  return <div className="card" />;
}
