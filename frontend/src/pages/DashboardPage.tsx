import Home from "../components/Home";
import KitchenBoard from "../components/KitchenBoard";
import { useAuth } from "../stores/auth";

/** Home, for phones and computers alike (see components/Home). A screen in the house
 * (the Kitchen) has the kitchen board as its dashboard. */
export default function DashboardPage() {
  const { membership } = useAuth();
  return membership?.is_screen ? <KitchenBoard /> : <Home />;
}
