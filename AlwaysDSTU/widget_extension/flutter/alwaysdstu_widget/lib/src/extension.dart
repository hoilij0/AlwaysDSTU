import 'package:flet/flet.dart';
import 'package:flutter/services.dart';

class Extension extends FletExtension {
  @override
  FletService? createService(Control control) => control.type == 'AlwaysDSTUWidget'
      ? ScheduleWidgetService(control: control) : null;
}

class ScheduleWidgetService extends FletService {
  ScheduleWidgetService({required super.control});
  static const channel = MethodChannel('alwaysdstu/widget');
  @override
  void init() {
    super.init();
    control.addInvokeMethodListener(invoke);
  }
  Future<dynamic> invoke(String name, dynamic args) => channel.invokeMethod(name, args);
  @override
  void dispose() {
    control.removeInvokeMethodListener(invoke);
    super.dispose();
  }
}
