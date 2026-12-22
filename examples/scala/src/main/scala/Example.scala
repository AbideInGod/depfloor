// UntypedActor is gone in Akka 2.6, so an upgrade would break this.
import akka.actor.{ActorRef, UntypedActor}

class Example(next: ActorRef) extends UntypedActor {
  override def onReceive(message: Any): Unit = next.tell(message, getSelf())
}
