interface DataTableProps {
  columns: string[];
  data: any[];
  loading?: boolean;
}
export function DataTable(props: DataTableProps) {
  return <table />;
}
