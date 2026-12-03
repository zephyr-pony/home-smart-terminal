"""车辆登记（D107）：网页/手机上填车牌，限行和算路都从这里取。

存在空间库（`agent.db` 的 vehicles 表），不进 `.env`：家里可能有两三辆车，
车也会换。工具只读；增删在网页「设置 → 车辆」。
"""

from domain.store import normalize_plate

KIND_LABELS = {
    "local": "本地号牌",
    "regional": "区域号牌",
    "foreign": "外地号牌",
}


class VehicleService:
    def __init__(self, store):
        self.store = store

    def list(self):
        return self.store.list_vehicles()

    def add(self, plate, name="", city="", plate_kind="local",
            cartype=0, is_default=False):
        return self.store.add_vehicle(
            plate, name=name, city=city, plate_kind=plate_kind,
            cartype=cartype, is_default=is_default,
        )

    def delete(self, vehicle_id):
        return self.store.delete_vehicle(vehicle_id)

    def set_default(self, vehicle_id):
        return self.store.set_default_vehicle(vehicle_id)

    def default(self):
        return self.store.get_default_vehicle()

    def pick(self, plate="", name=""):
        """按车牌或名字找车；都没给就用默认车。"""
        plate = normalize_plate(plate)
        name = str(name or "").strip()
        rows = self.list()
        if plate:
            for row in rows:
                if row["plate"] == plate:
                    return row
            return None
        if name:
            for row in rows:
                if name in (row["name"], row["plate"]):
                    return row
        return self.default()
