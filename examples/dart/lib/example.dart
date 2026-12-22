import 'package:http/http.dart' as http;

Future<void> download(Uri address, Future<void> cancelled) async {
  final request = http.AbortableRequest('GET', address, abortTrigger: cancelled);
  await http.Client().send(request);
}
